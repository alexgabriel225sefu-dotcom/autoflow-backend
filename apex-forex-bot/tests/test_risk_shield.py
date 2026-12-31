"""The client's loss limits stop new trades right before they are sent.

Each limit is exercised at the order gate, in the MT5 bridge and in the real
loop. A limit that is reached stays reached across a restart, a winning trade
and looser settings. An input that is not known refuses the trade.

Run: python3 tests/test_risk_shield.py
"""
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="risk-shield-")
os.environ["PAPER_TRADING"] = "false"

from apex import config, gates, market, strategies, user_store         # noqa: E402
from apex import user_loop as UL                                       # noqa: E402
from apex.brokers import mt5_bridge as mb                              # noqa: E402
from apex.platform import account_data, automation, ratelimit, store   # noqa: E402
from apex.platform import notifications, risk_shield as RS             # noqa: E402
from known_account import FLAT                                         # noqa: E402

config.PAPER_TRADING = False
gates.live_entitlement = lambda uid, u=None: ("allowed", "stubbed for test")
_fails = []
DAY = 86400


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f' {detail}'}")
    if not cond:
        _fails.append(name)


def raises(fn, kind=RuntimeError):
    try:
        fn()
    except kind as exc:
        return str(exc)
    return ""


def limits(**changes):
    return {**RS.DEFAULTS, **changes}


def alerts(uid):
    return [n["title"] for n in notifications.query(uid)["notifications"]]


def seed(uid, session=None, **fields):
    """What the running loop has stored for this user."""
    user_store.update(uid, {"strategy_session": {**strategies._default_session(),
                                                 **(session or {})}, **fields})
    strategies._sessions.pop(uid, None)


_units = [1000]


def gate(uid, **dash):
    _units[0] += 1000          # identical orders are the ledger's to refuse
    return gates.authorize_order(uid, symbol="EURUSD", side="BUY", units=_units[0], origin="test",
                                 user=user_store.load(uid), dash={**FLAT, **dash},
                                 bound_account="acc-1", bound_env="demo", bound_paper=False)[0]


print("\n[1] the order gate, one limit at a time")
seed("ok")
check("a flat account with no history may trade", bool(gate("ok")), gate("ok").as_dict())
RS.set_limits("ok", "acc-1", limits(dailyLossPercent=2))
seed("ok", {"dailyPnL": -199.0})
check("just under the daily limit may trade", bool(gate("ok")))

for name, session, fields, dash, want in (
        ("daily, realised", {"dailyPnL": -200.0}, {}, {}, "today's loss is 2.0%"),
        ("daily, realised plus open", {"dailyPnL": -120.0}, {}, {"floatingPnl": -80.0}, "today's loss"),
        ("daily, an open gain buys no room", {"dailyPnL": -200.0}, {}, {"floatingPnl": 500.0}, "today's loss"),
        ("account, from the highest balance", {"peakBalance": 10_700.0}, {}, {}, "below its highest balance"),
        ("account, open loss counts", {"peakBalance": 10_500.0}, {}, {"floatingPnl": -190.0}, "below its highest"),
        ("three losses in a row", {}, {"loss_streak": 3, "last_loss_at": time.time()}, {}, "3 losing trades"),
        ("an unread close counts as a loss", {}, {"loss_streak": 2, "loss_streak_unread": 1,
         "last_loss_at": time.time(), "last_close_at": time.time()}, {}, "3 losing trades")):
    uid = f"limit-{name}".replace(" ", "-").replace(",", "")
    seed(uid, session, **fields)
    RS.set_limits(uid, "acc-1", limits(dailyLossPercent=2, accountLossPercent=6, maxConsecutiveLosses=3))
    got = gate(uid, **dash)
    check(f"{name}: refused", got.reason == "RISK_HALTED" and want in got.detail, got.as_dict())
    check(f"{name}: the client is told once", gate(uid, **dash).allowed is False
          and len(alerts(uid)) == 1, alerts(uid))
    check(f"{name}: another account of the same client keeps its own limits",
          RS.read(uid, "acc-2") == {"limits": RS.DEFAULTS, "halt": None, "peakReset": False})

yesterday = {"lastResetDay": "2000-01-01", "dailyPnL": -900.0}
seed("yesterday", yesterday, loss_streak=5, last_loss_at=time.time() - DAY)
check("yesterday's losses do not count today", bool(gate("yesterday")), gate("yesterday").as_dict())

print("\n[2] an input that is not known refuses, and is not stored as a pause")
for name, session, fields, dash in (
        ("daily P&L", {"dailyPnL": None}, {}, {}),
        ("daily P&L NaN", {"dailyPnL": float("nan")}, {}, {}),
        ("highest balance", {"peakBalance": "x"}, {}, {}),
        ("losing streak", {}, {"loss_streak": "many"}, {}),
        ("open result", {}, {}, {"floatingPnl": None}),
        ("a position without a price", {}, {}, {"equitySource": "partial"}),
        ("balance", {}, {}, {"balance": None}),
        ("zero balance", {}, {}, {"balance": 0, "startBalance": 0})):
    uid = f"unknown-{name}".replace(" ", "-")
    seed(uid, session, **fields)
    got = gate(uid, **dash)
    check(f"{name}: refused", got.reason == RS.UNKNOWN and "New trades" in got.detail.replace("new", "New"),
          got.as_dict())
    check(f"{name}: no pause is stored", RS.read(uid, "acc-1")["halt"] is None)
seed("no-dash")
check("no figures at all: refused", gates.authorize_order(
    "no-dash", symbol="EURUSD", side="BUY", units=1000, user=user_store.load("no-dash"), dash={},
    bound_account="acc-1", bound_env="demo", bound_paper=False)[0].reason == RS.UNKNOWN)
seed("store")
with patch.object(RS, "_document", side_effect=RS.Unreadable(RS._UNREADABLE)):
    check("limits that cannot be read: refused", gate("store").reason == RS.UNKNOWN)
with patch.object(user_store, "read_fields_strict", side_effect=user_store.StoreUnavailable("down")):
    check("history that cannot be read: refused", gate("store").reason == RS.UNKNOWN)
for damaged in ([], {"acc-1": 3}, {"acc-1": {"limits": {"dailyLossPercent": "2"}}},
                {"acc-1": {"limits": limits(dailyLossPercent=90)}}, {"acc-1": {"halt": {"code": "?"}}},
                {"acc-1": {"halt": "yes"}}):
    store._write(RS._k("store"), damaged)
    check(f"damaged limits {str(damaged)[:40]}: refused", gate("store").reason == RS.UNKNOWN)
seed("bug")
with patch.object(RS, "breach", side_effect=ZeroDivisionError):
    check("a fault inside the check refuses", gate("bug").reason == RS.UNKNOWN)

print("\n[3] a pause lasts")
seed("lasting", {"dailyPnL": -450.0})
check("paused", gate("lasting").reason == "RISK_HALTED")
seed("lasting", {"dailyPnL": 300.0})
check("a win the same day does not lift it", gate("lasting").reason == "RISK_HALTED")
strategies._sessions.clear()
check("a restart does not lift it", RS.read("lasting", "acc-1")["halt"]["code"] == RS.DAILY)
RS.set_limits("lasting", "acc-1", limits())
check("changing the limits does not lift it", gate("lasting").reason == "RISK_HALTED")
check("the client cannot lift a daily pause", "00:00 UTC" in raises(
    lambda: RS.resume("lasting", "acc-1"), RS.NotResumable))
tomorrow = time.time() + DAY
with patch.object(RS, "_today", lambda now=None: time.strftime("%Y-%m-%d", time.gmtime(now or tomorrow))):
    check("it ends the next UTC day", RS.read("lasting", "acc-1")["halt"] is None)

seed("account", {"peakBalance": 14_000.0})
check("account limit: paused", gate("account").reason == "RISK_HALTED")
with patch.object(RS, "_today", lambda now=None: "2999-01-01"):
    check("account limit: still paused another day", RS.read("account", "acc-1")["halt"])
RS.halt("account", "acc-1", RS.DAILY, "x")
check("a daily pause does not replace it", RS.read("account", "acc-1")["halt"]["code"] == RS.ACCOUNT)
RS.resume("account", "acc-1")
check("the client can resume it", bool(gate("account")), gate("account").as_dict())
check("resuming twice says so", "not paused" in raises(
    lambda: RS.resume("account", "acc-1"), RS.NotResumable))
seed("unsaved", {"dailyPnL": -450.0})
with patch.object(store, "_write_strict", side_effect=user_store.StoreUnavailable("down")):
    check("a pause that could not be stored still refuses", gate("unsaved").reason == "RISK_HALTED")


class Terminal:
    def __init__(self, uid):
        self.uid, self.secret, self.equity = uid, mb.generate_secret(uid), 10_000
        self.sync()
        user_store.update(uid, {"active": True, "broker_kind": "mt5",
                                "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
        automation._write(uid, {"state": automation.RUNNING})
        self.broker = mb.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))
        self.sync()

    def sync(self, hold=""):
        now = int(time.time())
        newest = now // 300 * 300
        code, reply = mb.handle_sync(
            f"SECRET={self.secret}\nEA_VERSION=2.28\nBROKER_TIME={now}\nUTC_OFFSET=0\nCURRENCY=USD\n"
            f"MARGIN_MODE=HEDGING\nPOSITIONS={hold.count('HOLD=')}\n"
            "SESSION=session\nINSTALL=instance\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
            f"TIMEFRAME=5\nBALANCE=10000\nEQUITY={self.equity}\nLEVERAGE=100\nMARKET_WATCH=1\n"
            "WATCH=EURUSD|1.1499|1.1500|100000|0.01|0.01|50|5|4\n" + hold
            + "".join(f"BAR=EURUSD|{newest - i * 300}|1.1498|1.1502|1.1496|1.15|10\n"
                      for i in reversed(range(80))))
        assert code == 200, reply
        return reply

    def open(self, key):
        return self.broker.place_order("BUY", 10_000, "EURUSD", sl=1.1, tp=1.2, intent_id=key)

    def tick(self):
        """One pass of the real loop, on a strategy that always wants to buy."""
        broker, cfg = UL._make_broker(user_store.load(self.uid), self.uid)
        cfg.SYMBOL, cfg.TIMEFRAME = "EURUSD", "5m"
        cfg.HTF_CONFIRM = cfg.NEWS_FILTER = False
        user_store.update(self.uid, {"automation": "full", "license_key": "test"})
        UL._loops[self.uid] = {"running": True}
        buy = {"action": "BUY", "confidence": 99, "reasoning": "test"}
        strategy = SimpleNamespace(signal=lambda frame: buy, strategy_version="1", id="test")
        with patch.object(UL, "_make_broker", lambda *a, **k: (broker, cfg)), \
                patch.object(UL.ai, "signal_for_mode", lambda *a, **k: buy), \
                patch("apex.strategy_api.get", lambda *a, **k: strategy), \
                patch.object(market, "is_weekend_close_window", lambda *a: False), \
                patch.object(UL.time, "sleep", side_effect=Stop):
            try:
                UL._loop(self.uid, None)
            except Stop:
                pass
        return cfg, [s["reason"] for s in (UL.get_dash(self.uid) or {}).get("skips", [])]


class Stop(BaseException):
    pass


ACCOUNT = RS.mt5_account("42", "Demo-A")
HOLD = "HOLD=EURUSD|11|BUY|0.1|1.1|1.05|1.3|5\n"

print("\n[4] the MT5 bridge")
ea = Terminal("mt5")
check("HALTED=0 comes before any command", ea.sync().startswith("OK\nHALTED=0\n"))
check("OPEN is queued", ea.open("a")["status"] == "QUEUED")
ea.equity = 9_500
reply = ea.sync()
check("an open loss over the limit holds the queued OPEN back",
      "|OPEN|" not in reply and "HALTED=1\n" in reply, reply)
ea.equity = 10_000
check("and stays paused when the loss recovers", "HALTED=1\n" in ea.sync(HOLD))
why = raises(lambda: ea.open("b"))
check("a new OPEN is refused with the reason", "RISK_HALTED" in why and "today's loss" in why, why)
check("the refusal is known not to have reached the broker", not UL.broker_result_ambiguous(why))
check("MODIFY is delivered", ea.broker.amend_sltp(11, 1.06, 1.3, "EURUSD")
      and "|MODIFY|11|" in ea.sync(HOLD))
check("CLOSE is delivered", ea.broker.close_position_by_id("11", request_id="r")["status"] == "QUEUED"
      and "|CLOSE|11|" in ea.sync(HOLD))
with patch.object(store, "_read_strict", side_effect=user_store.StoreUnavailable("down")):
    why = raises(lambda: Terminal.open(ea, "c"))
    check("limits that cannot be read refuse OPEN", "could not be checked" in why, why)
    check("...and that is not ambiguous either", not UL.broker_result_ambiguous(why))
cfg = UL._make_broker(user_store.load(ea.uid), ea.uid)[1]
with patch.object(UL, "_make_broker", lambda *a, **k: (ea.broker, cfg)):
    answer = UL.force_trade(ea.uid, "BUY", symbol="EURUSD", lots=0.01, intent_id="manual")
check("a manual or approved order says why", "today's loss" in str(answer.get("error")), answer)

print("\n[5] the real loop")
ea = Terminal("loop")
RS.set_limits(ea.uid, ACCOUNT, limits(dailyLossPercent=1.5, accountLossPercent=5, maxConsecutiveLosses=2))
cfg, skips = ea.tick()
check("the loop runs on the client's tighter limits",
      (cfg.MAX_DAILY_LOSS_PCT, cfg.MAX_DD_PCT, cfg.MAX_CONSECUTIVE_LOSSES) == (1.5, 5.0, 2))
check("and still trades inside them", "|OPEN|BUY|" in ea.sync(), skips)
RS.set_limits(ea.uid, ACCOUNT, limits())
check("loosening them gives the rule's own limits back",
      UL._apply_shield(ea.uid, cfg) and (cfg.MAX_DAILY_LOSS_PCT, cfg.MAX_DD_PCT) == cfg.RULE_LOSS_LIMITS)

ea = Terminal("loop-streak")
seed(ea.uid, loss_streak=2, last_loss_at=time.time())
RS.set_limits(ea.uid, ACCOUNT, limits(maxConsecutiveLosses=2))
_, skips = ea.tick()
check("the losing streak stops the loop's entry", "|OPEN|" not in ea.sync()
      and any("2 los" in s for s in skips), skips)
check("and the pause is stored", RS.read(ea.uid, ACCOUNT)["halt"]["code"] == RS.STREAK)

ea = Terminal("loop-account")
seed(ea.uid, {"peakBalance": 20_000.0})
ea.tick()
check("the loop stores an account-loss pause", RS.read(ea.uid, ACCOUNT)["halt"]["code"] == RS.ACCOUNT)
RS.resume(ea.uid, ACCOUNT)
_, skips = ea.tick()
check("after resuming, the loss is measured from today's balance",
      strategies.get_session(ea.uid)["peakBalance"] == 10_000
      and RS.read(ea.uid, ACCOUNT)["peakReset"] is False)
check("and the loop trades again", "|OPEN|BUY|" in ea.sync(), skips)

ea = Terminal("loop-unreadable")
with patch.object(RS, "_document", side_effect=RS.Unreadable(RS._UNREADABLE)):
    _, skips = ea.tick()
    check("limits that cannot be read stop the loop's entry",
          any("could not be checked" in s for s in skips) and "|OPEN|" not in ea.sync(), skips)

print("\n[6] the exposure alert")
row = {"symbol": "EUR_USD", "side": "BUY", "units": 50_000, "entryPrice": 1.15, "stopLoss": 1.14}
low = limits(exposureAlertPercent=4)
check("open risk above the level alerts", "above" in (RS.exposure_alert("exp", "a", [row], 10_000, low) or ""))
check("once a day", RS.exposure_alert("exp", "a", [row], 10_000, low) is None)
check("it is an alert, not a pause", RS.read("exp", "a")["halt"] is None)
check("below the level is quiet", RS.exposure_alert("exp", "b", [row], 100_000, low) is None)
check("a stop already in profit risks nothing",
      RS.exposure_alert("exp", "c", [{**row, "stopLoss": 1.16}], 1_000, low) is None)
for change in ({"stopLoss": None}, {"stopLoss": 0}, {"units": None}):
    name = f"no {list(change)[0]} {list(change.values())[0]}"
    check(f"{name}: says it cannot be measured",
          "cannot be measured" in (RS.exposure_alert("exp", name, [{**row, **change}], 1e9, low) or ""))
check("no positions is quiet", RS.exposure_alert("exp", "d", [], 10_000, low) is None)

print("\n[7] the client's requests")


def http(method, route="risk/shield", body=None, uid="web"):
    return RS.http(method, route, uid, body)


user_store.update("web", {"broker_kind": "mt5", "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
status, view = http("GET")
check("defaults are the platform's own limits", status == 200 and view["limits"] == RS.DEFAULTS
      and view["halt"] is None and view["account"] == ACCOUNT, view)
status, view = http("PUT", body=limits(dailyLossPercent=1))
check("a tighter limit is saved", status == 200 and http("GET")[1]["limits"]["dailyLossPercent"] == 1)
for bad in ({}, {"dailyLossPercent": 1}, limits(dailyLossPercent=4.1), limits(dailyLossPercent=0),
            limits(dailyLossPercent="1"), limits(dailyLossPercent=True), limits(dailyLossPercent=float("nan")),
            limits(maxConsecutiveLosses=6), limits(maxConsecutiveLosses=1.5), limits(extra=1), None):
    check(f"refused: {str(bad)[:60]}", http("PUT", body=bad)[0] == 400)
check("a bad request changes nothing", http("GET")[1]["limits"]["dailyLossPercent"] == 1)
check("resume without a pause is refused", http("POST", "risk/shield/resume")[0] == 409)
RS.halt("web", ACCOUNT, RS.ACCOUNT, "test")
check("an account pause is shown as resumable", http("GET")[1]["halt"]["canResume"] is True)
check("and can be resumed", http("POST", "risk/shield/resume")[1]["halt"] is None)
check("other methods are refused", http("DELETE")[0] == 405)
with patch.object(store, "_read_strict", side_effect=user_store.StoreUnavailable("down")):
    check("limits that cannot be read are an error, not defaults", http("GET")[0] == 503)
check("changes are rate limited as controls", ratelimit.classify("PUT", "risk/shield") == "control"
      and ratelimit.classify("GET", "risk/shield") == "default")
check("erasing the account erases the limits", account_data._A4T_CATEGORY["shield"] == "riskLimits")

print("\n[8] the EA")
source = open(os.path.join(ROOT, "mt5", "ApexBridge.mq5"), encoding="utf-8").read()
handler = source[source.index("void HandleCommand"):]
check("each reply starts as halted", "g_openHalted = true; // until this reply" in source)
check("only HALTED=0 clears it", 'g_openHalted = (lines[i] != "HALTED=0")' in source)
check("OPEN is refused before anything is reserved or sent",
      handler.index("if(g_openHalted)") < handler.index("ReserveCommand(id)") < handler.index("trade.Buy("))
check("CLOSE and MODIFY do not look at it", handler.count("g_openHalted") == 1)

print(f"\n{'ALL PASSED' if not _fails else f'FAILED ({len(_fails)}): {_fails}'}\n")
sys.exit(1 if _fails else 0)
