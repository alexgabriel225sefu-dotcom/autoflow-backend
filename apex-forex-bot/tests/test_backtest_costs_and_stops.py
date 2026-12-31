"""Backtest trades worked out by hand: fills, stops, costs, swap and rule exits.

Every expected number below is arithmetic a reader can redo on paper. EURUSD, so
one pip is 0.0001.

Run: python3 tests/test_backtest_costs_and_stops.py
"""
import os
import sys
import tempfile
from datetime import datetime, timezone
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-backtest-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("APP_ENV", "test")

from apex.platform import api, automation_setup, backtest, backtest_costs  # noqa: E402
from apex.platform import backtest_run, broker_read, ruledoc                # noqa: E402

_fails = []
HOUR = 3600


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f' {detail}'}")
    if not cond:
        _fails.append(name)


def near(a, b, tolerance=1e-6):
    return a is not None and abs(a - b) < tolerance


def utc(*parts):
    return int(datetime(*parts, tzinfo=timezone.utc).timestamp())


def bar(t, o, h, low, c):
    return {"time": t, "open": o, "high": h, "low": low, "close": c, "volume": 100}


def scripted(**by_index):
    """A signal that answers {bar index: side} and nothing else."""
    state = {"i": -1}

    def signal(_candle):
        state["i"] += 1
        side = by_index.get(f"b{state['i']}")
        return {"side": side} if side else None
    return signal


def run(candles, rule, signal, **costs):
    with patch.object(backtest, "_rule_signal", lambda *a: signal):
        return backtest.run(candles, rule=rule, symbol="EURUSD", timeframe="1h", **costs)


PIPS = {"stopLoss": {"mode": "pips", "pips": 20}, "takeProfit": {"mode": "pips", "pips": 40}}
# Tuesday 9 June 2026. New York closes at 21:00 UTC in summer.
T0 = utc(2026, 6, 9, 18)

print("\n[1] one winning buy, every cost taken off")
# Signal on bar 0. Filled at bar 1's open, 1.1000. Target 1.1040, hit in bar 4.
candles = [bar(T0, 1.0990, 1.1000, 1.0985, 1.0998),
           bar(T0 + HOUR, 1.1000, 1.1010, 1.0990, 1.1005),
           bar(T0 + 2 * HOUR, 1.1005, 1.1015, 1.1000, 1.1010),
           bar(T0 + 3 * HOUR, 1.1010, 1.1020, 1.1005, 1.1015),
           bar(T0 + 4 * HOUR, 1.1015, 1.1050, 1.1010, 1.1045)]
r = run(candles, PIPS, scripted(b0="BUY"), spread_pips=1.5, slippage_pips=0.5,
        commission_pips=0.7, swap_long_pips=-0.6, swap_short_pips=0.2)
t = r["trades"][0]
check("filled at the next bar's open", t["entry"] == 1.1000 and t["index"] == 1 and t["signalIndex"] == 0, t)
check("stop and target sit 20 and 40 pips away", near(t["stop"], 1.0980) and near(t["target"], 1.1040), t)
check("it leaves at the target in bar 4", t["exitReason"] == "target" and t["exitIndex"] == 4, t)
check("one night is charged: 19:00 to 22:00 UTC crosses 17:00 New York", t["nights"] == 1, t)
# +40 - 1.5 - 0.5 - 0.7 - 0.6 = +36.7 pips
check("each cost is its own line", t["pips"] == {"gross": 40.0, "spread": -1.5, "slippage": -0.5,
                                                "commission": -0.7, "swap": -0.6, "net": 36.7}, t["pips"])
check("the price result is the same 36.7 pips", near(t["pnl"], 0.00367), t["pnl"])
check("the totals are the trade", r["pips"] == t["pips"], r["pips"])
check("swap is not listed as missing", not any(x == "swap" for x in r["notModelled"]), r["notModelled"])

print("\n[2] a losing sell that earns swap")
# Filled at 1.1000, stop 1.1020 reached in bar 4. -20 - 2 + 0.2 = -21.8 pips
rising = [*candles[:4], bar(T0 + 4 * HOUR, 1.1015, 1.1030, 1.1010, 1.1025)]
rising[3] = bar(T0 + 3 * HOUR, 1.1010, 1.1018, 1.1005, 1.1015)
t = run(rising, PIPS, scripted(b0="SELL"), spread_pips=1.5, slippage_pips=0.5,
        swap_long_pips=-0.6, swap_short_pips=0.2)["trades"][0]
check("stopped out 20 pips higher", t["exitReason"] == "stop" and near(t["exit"], 1.1020), t)
check("the swap is a credit", t["pips"]["swap"] == 0.2 and t["pips"]["net"] == -21.8, t["pips"])
r = run(candles, PIPS, scripted(b0="BUY"))
check("no swap rate given: said, not counted as zero", "swap" in r["notModelled"]
      and r["assumptions"]["swapLongPips"] is None, r["notModelled"])

print("\n[3] swap nights")
nights = backtest_costs.swap_nights
check("summer: 20:59 to 21:00 UTC is one night", nights(utc(2026, 6, 9, 20, 59), utc(2026, 6, 9, 21)) == 1)
check("winter: the same minutes are none, the close is 22:00",
      nights(utc(2026, 1, 13, 20, 59), utc(2026, 1, 13, 21)) == 0
      and nights(utc(2026, 1, 13, 21), utc(2026, 1, 13, 22)) == 1)
check("Wednesday counts three", nights(utc(2026, 6, 10, 20), utc(2026, 6, 10, 22)) == 3)
check("a full week is seven", nights(utc(2026, 6, 8, 12), utc(2026, 6, 15, 12)) == 7)
check("a weekend is none", nights(utc(2026, 6, 13, 0), utc(2026, 6, 15, 0)) == 0)
check("the clocks change on 8 March and 1 November 2026",
      [backtest_costs._new_york_close_utc(datetime(2026, m, d).date()).hour
       for m, d in ((3, 7), (3, 8), (10, 31), (11, 1))] == [22, 21, 21, 22])
check("a missing time is unknown", nights(None, T0) is None)

print("\n[4] an ATR stop is the one the live engine places")
ATR_RULE = {"stopLoss": {"mode": "atr", "atrMultiple": 1.5}, "takeProfit": {"mode": "rr", "rr": 2.0}}
# Every bar spans exactly 20 pips, so ATR(14) is 20: stop 2.5x = 50, target 5x = 100.
wide = [bar(T0 + i * HOUR, 1.1000, 1.1010, 1.0990, 1.1000) for i in range(20)]
t = run(wide, ATR_RULE, scripted(b15="BUY"))["trades"][0]
check("stop 50 pips, target 100 pips", near(t["stop"], 1.0950) and near(t["target"], 1.1100), t)
quiet = [bar(T0 + i * HOUR, 1.1000, 1.1002, 1.0998, 1.1000) for i in range(20)]
t = run(quiet, ATR_RULE, scripted(b15="BUY"))["trades"][0]
check("a quiet market gets the engine's 20-pip floor, target twice that",
      near(t["stop"], 1.0980) and near(t["target"], 1.1040), t)
t = run(quiet, ATR_RULE, scripted(b15="BUY"), spread_pips=8)["trades"][0]
check("or four spreads when that is wider", near(t["stop"], 1.0968), t)
spike = [*wide[:16], bar(T0 + 16 * HOUR, 1.1000, 1.1040, 1.0960, 1.1000), *wide[17:]]
t = run(spike, ATR_RULE, scripted(b15="BUY"))["trades"][0]
check("the fill bar's own range does not change the stop", near(t["stop"], 1.0950), t)
r = run(wide[:10], ATR_RULE, scripted(b3="BUY"))
check("too few bars for ATR: not traded, and counted", r["tradeCount"] == 0 and r["signalsWithoutStop"] == 1, r)
check("the difference from the rule's own multiple is stated",
      "your rule says 1.5x" in r["assumptions"]["stop"], r["assumptions"]["stop"])
rule = {"stopLoss": {"mode": "pips", "pips": 30}, "takeProfit": {"mode": "pips", "pips": 10}}
t = run(wide, rule, scripted(b0="BUY"))["trades"][0]
check("a target inside the stop becomes twice the stop, as live", near(t["target"], 1.1060), t)

print("\n[5] the rule's own exit closes at the next bar's open")
doc = ruledoc.blank(user_id="u", account_id="a", symbols=["EURUSD"], timeframe="1h")
doc.update(PIPS, state="active", sides="BUY")
# In at any hour; out once the RSI(2) of closed bars is above 90.
doc["entry"] = {"combine": "AND", "conditions": [{"id": "weekday", "params": {"days": [0, 1, 2, 3, 4]}}]}
doc["exit"] = {"combine": "OR", "conditions": [{"id": "rsi", "params": {"period": 2, "op": "above", "value": 90}}]}
steps = [1.1000, 1.1002, 1.1001, 1.0999, 1.1003, 1.1006, 1.1008, 1.1010]
path = [bar(T0 + i * HOUR, steps[i], max(steps[i:i + 2]) + .0001, min(steps[i:i + 2]) - .0001, steps[i + 1])
        for i in range(len(steps) - 1)]
r = backtest.run(path, rule=doc, symbol="EURUSD", timeframe="1h")
exits = [t for t in r["trades"] if t["exitReason"] == "rule exit"]
check("a rule exit is used", bool(exits), r["trades"])
check("filled at that next open", all(t["exit"] == path[t["exitIndex"]]["open"] for t in exits), exits)

print("\n[6] a schedule reads the bar's close, as the live loop does")
doc = dict(doc, exit={"combine": "OR", "conditions": [{"id": "rsi", "params": {"op": "above", "value": 100}}]},
           schedule={"timezone": "UTC", "days": [], "windows": [{"from": "20:00", "to": "21:00"}]})
r = backtest.run(path, rule=doc, symbol="EURUSD", timeframe="1h")
check("the bar opening 19:00 closes at 20:00 and is the first allowed",
      r["trades"][0]["signalIndex"] == 1, r["trades"][:1])

r = backtest.run(path, rule=dict(doc, schedule={"timezone": "nowhere"}), symbol="EURUSD", timeframe="1h")
check("a rule refused on every bar says why there are no trades",
      r["tradeCount"] == 0 and "timezone" in r["mostRefusals"], r["mostRefusals"])

print("\n[7] run on the account's own bars")
now = T0 + 5 * HOUR + 60
read = {"status": "ok", "candles": [*candles, bar(T0 + 5 * HOUR, 1.1045, 1.2, 1.0, 1.15)]}
asked = []


def fake_candles(user_id, **kw):
    asked.append((user_id, kw))
    return read


with patch.object(broker_read, "candles", fake_candles), \
        patch.object(broker_read, "quote", lambda *a, **k: {"status": "ok", "bid": 1.1, "ask": 1.1002}):
    out = backtest_run.latest("u", dict(doc, schedule={}), {"bars": 250}, now=now)
    check("the bar still forming is left out", len(out["candles"]) == 5, len(out["candles"]))
    check("the chart gets the bars the figures came from", out["candles"] == candles)
    check("the spread is the live one, and says so", near(out["assumptions"]["spreadPips"], 2.0)
          and out["assumptions"]["spreadSource"] == "the live quote", out["assumptions"])
    for bad in ({"bars": 7}, {"spreadPips": -1}, {"slippagePips": "x"}, {"swapLongPips": "nan"}):
        try:
            backtest_run.latest("u", doc, bad, now=now)
            check(f"refused: {bad}", False)
        except ValueError:
            check(f"refused: {bad}", True)
with patch.object(broker_read, "candles", lambda *a, **k: {"status": "unavailable", "reason": "offline"}):
    check("no bars is unavailable, not an empty result",
          backtest_run.latest("u", doc, {}) == {"status": "unavailable", "reason": "offline"})
with patch.object(broker_read, "candles", fake_candles), \
        patch.object(broker_read, "quote", side_effect=RuntimeError("down")):
    out = backtest_run.latest("u", dict(doc, schedule={}), {}, now=now)
    check("an unread spread is named as assumed", "assumed" in out["assumptions"]["spreadSource"])

print("\n[8] a setup that has not been started")
setup = {"symbols": ["EURUSD"], "timeframe": "1h", "strategy": "trend",
         "stopLossPips": 25, "takeProfitPips": 50}
built = automation_setup.backtest_rule("u", setup)
check("its own stop, target and strategy are used", built["strategy"] == "trend"
      and built["stopLoss"]["pips"] == 25 and built["takeProfit"]["pips"] == 50, built)
for name, change in (("an unknown strategy", {"strategy": "nope"}), ("both sources", {"sourceRuleId": "x"}),
                     ("no stop", {"stopLossPips": None}), ("an index", {"symbols": ["US30"]}),
                     ("a bad timeframe", {"timeframe": "7h"})):
    try:
        automation_setup.backtest_rule("u", {**setup, **change})
        check(f"refused: {name}", False)
    except ValueError:
        check(f"refused: {name}", True)
with patch.object(api, "_spend_broker_read", lambda uid: None), \
        patch.object(broker_read, "candles", fake_candles), \
        patch.object(broker_read, "quote", side_effect=RuntimeError("down")), \
        patch.object(backtest_run.time, "time", lambda: now):
    forged = {**setup, "entry": {"conditions": [{"id": "weekday"}]}, "state": "active"}
    status, body = api._roadmap_analysis("backtest", {"setup": forged, "bars": 250}, user_id="someone")
check("the route runs it for the signed-in user only", status == 200 and body["status"] == "ok"
      and asked[-1][0] == "someone" and asked[-1][1]["symbol"] == "EURUSD", body)
check("nothing was stored", not api._store.active_docs("someone"))

print(f"\n{'ALL PASSED' if not _fails else f'FAILED ({len(_fails)}): {_fails}'}\n")
sys.exit(1 if _fails else 0)
