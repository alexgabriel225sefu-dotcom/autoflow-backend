"""Plain-language trade explanations: the journal stops dropping the
decision reasoning, and explain_trade() turns the row into a short,
factual sentence — never a profit or performance claim.

WHAT THESE TESTS WILL NOT ACCEPT

* _log_trade dropping entryReasoning/entryRiskUsd/entryRiskPct/closeReason/
  closeReasoning on the floor — the exact bug this feature fixes.
* _ENTRY_META_KEYS silently stripping the three new entry* fields on a
  restart or a live position re-read (the same class of bug the tuple's own
  docstring already warns about for every other entry* field).
* explain_trade() crashing, or inventing a value, for a row that predates
  this feature and is missing some or all of the new fields.
* Any of the ten user_loop.py close sites forgetting to set closeReason, or
  setting one explain.py's _CLOSE_CODES does not recognise.
* explain_trade() reading netPnl/grossPnl at all, or any output text using
  profit/performance language ("profit", "win", "won", "success").
* trades_read._trade() not carrying the explanation through to the API row.

Run: python3 tests/test_journal_explanations.py
"""
import os
from pathlib import Path
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="journal-explanations-")
os.environ.pop("UPSTASH_REDIS_REST_URL", None)
os.environ.pop("UPSTASH_REDIS_REST_TOKEN", None)

from apex import config, user_loop, user_store                      # noqa: E402
from apex.platform import explain                                    # noqa: E402
from apex.platform import trades_read                                # noqa: E402

config.PAPER_TRADING = False
_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}")
        if detail:
            print(f"      got: {detail}")
        _fails.append(name)


print("\n[1] explain_trade(): entry sentence, risk, stops, reasoning")
row = {
    "side": "BUY", "strategy": "Turtle breakout", "strategyId": "turtle_breakout",
    "regime": "trending", "confidence": 78, "atr": 0.0012, "probability": 0.61,
    "evR": 0.35, "slPips": 18, "tpPips": 36,
    "entryReasoning": "Breakout above the 20-bar high with rising volume.",
    "entryRiskUsd": 42.5, "entryRiskPct": 1.7,
    "closeReason": "TAKE_PROFIT",
}
x = explain.explain_trade(row)
check("entry names the strategy and direction",
      x["entry"] == "Opened long by the Turtle breakout strategy, in a trending regime.", x["entry"])
check("exit resolves the close code to its sentence",
      x["exit"] == "Closed at its take-profit target.", x["exit"])
check("headline combines entry + exit, short",
      x["headline"] == x["entry"] + " " + x["exit"], x["headline"])
check("risk states the dollar amount and percent",
      x["risk"] == "Risked $42.50 (1.7% of balance) at entry.", x["risk"])
check("stops states both distances", x["stops"] == "Set stop 18 pips / target 36 pips at entry.", x["stops"])
check("reasoning is carried through verbatim", x["reasoning"] == row["entryReasoning"])
check("signal carries the key indicator values",
      x["signal"] == {"confidence": 78, "regime": "trending", "atr": 0.0012,
                       "probability": 0.61, "evR": 0.35}, x["signal"])
check("closeReasonCode is exposed", x["closeReasonCode"] == "TAKE_PROFIT")

print("\n[2] every known close code resolves, and an unknown one falls back "
      "to the free-text closeReasoning rather than silently vanishing")
for code in ("TAKE_PROFIT", "STOP_LOSS", "PROTECTIVE_STOP", "WEEKEND_FLATTEN",
             "NEWS_EXIT", "STRATEGY_EXIT", "SAFETY_CLOSE", "BROKER_CLOSE",
             "MANUAL", "EMERGENCY_STOP"):
    sentence = explain.explain_trade({"closeReason": code})["exit"]
    check(f"{code} has a plain sentence", bool(sentence) and sentence[0].isupper()
          and sentence.endswith("."), sentence)
unknown = explain.explain_trade({"closeReason": "SOME_FUTURE_CODE",
                                 "closeReasoning": "a free-text fallback reason"})
check("an unrecognised code falls back to the free text",
      unknown["exit"] == "a free-text fallback reason.", unknown["exit"])
no_code = explain.explain_trade({"closeReasoning": "manual note, no code set"})
check("no code at all still uses the free text", no_code["exit"] is not None)

print("\n[3] a row that predates this feature degrades gracefully — no "
      "crash, no guessed values")
old_row = {"time": "2026-01-01 00:00:00", "symbol": "EURUSD", "entry": 1.1,
           "exit": 1.105, "grossPnl": 50.0, "netPnl": 48.0}
try:
    old = explain.explain_trade(old_row)
    check("an old row with no decision fields never raises", True)
except Exception as e:
    check("an old row with no decision fields never raises", False, str(e))
else:
    check("entry falls back to the generic 'Opened.'", old["entry"] == "Opened.", old["entry"])
    check("no exit sentence when nothing was recorded", old["exit"] is None)
    check("no risk sentence when nothing was recorded", old["risk"] is None)
    check("no signal dict when nothing was recorded", old["signal"] is None)
check("None itself never raises", isinstance(explain.explain_trade(None), dict))
check("a non-dict never raises", isinstance(explain.explain_trade("garbage"), dict))

print("\n[4] explain_trade() never reads netPnl/grossPnl, and nothing it "
      "produces is a profit or performance claim")
same_sentence = explain.explain_trade({**row, "netPnl": 500.0})
loss_sentence = explain.explain_trade({**row, "netPnl": -500.0})
check("the explanation does not change with the trade's result",
      same_sentence == loss_sentence, (same_sentence, loss_sentence))
_prose_fields = ("headline", "entry", "exit", "risk", "stops", "reasoning")
_full_text = " ".join(str(same_sentence[f]) for f in _prose_fields if same_sentence.get(f)).lower()
for banned in ("profitable", "profitably", "in profit", "a profit", "won",
               "win ", "success", "winning", "losing"):
    # "take-profit"/"take-profit target" is the ORDER TYPE's name, not a
    # performance claim — explicitly not on this list.
    check(f"no performance language ({banned!r})", banned not in _full_text, _full_text)

print("\n[5] _log_trade: entryReasoning/entryRiskUsd/entryRiskPct and "
      "closeReason/closeReasoning actually reach the persisted journal row "
      "— the exact fields this feature stops dropping")
uid = "journal-explanations"
user_store.update(uid, {"active": True, "broker_kind": "ctrader"}, strict=True)
pos = {"symbol": "EURUSD", "entryConfidence": 70, "entryRegime": "trending",
       "entryStrategyId": "mean_reversion", "entryStrategyVersion": "3",
       "entrySide": "BUY", "entryReasoning": "RSI oversold bounce setup.",
       "entryRiskUsd": 30.0, "entryRiskPct": 1.2, "entrySlPips": 15, "entryTpPips": 30}
record = {"action": "CLOSE", "symbol": "EURUSD", "time": "2026-01-02 10:00:00",
          "entryPrice": 1.1, "price": 1.103, "netPnl": 29.0, "grossPnl": 30.0,
          "reasoning": "closed on the strategy's own exit signal",
          "closeReason": "STRATEGY_EXIT"}
ok = user_loop._log_trade(uid, record, pos)
check("the journal accepted the row", ok is True)
saved = user_store.load_trades(uid)[-1]
check("entryReasoning reached the row", saved.get("entryReasoning") == pos["entryReasoning"], saved)
check("entryRiskUsd reached the row", saved.get("entryRiskUsd") == 30.0)
check("entryRiskPct reached the row", saved.get("entryRiskPct") == 1.2)
check("closeReason reached the row", saved.get("closeReason") == "STRATEGY_EXIT")
check("closeReasoning (the close-time free text) reached the row",
      saved.get("closeReasoning") == record["reasoning"])
check("the saved row itself explains cleanly",
      explain.explain_trade(saved)["exit"] == "Closed on the strategy's own exit signal.")

print("\n[6] a row with no entry snapshot at all (broker-side reconciliation, "
      "position long gone) still journals and still explains without "
      "crashing — the documented 'unlabelled but still written' case")
bare_record = {"action": "BROKER_CLOSE", "symbol": "GBPUSD",
               "time": "2026-01-03 10:00:00", "price": 1.25, "netPnl": -5.0,
               "closeReason": "BROKER_CLOSE"}
ok2 = user_loop._log_trade(uid, bare_record, None)
check("an unlabelled close still journals", ok2 is True)
saved2 = user_store.load_trades(uid)[-1]
check("closeReason still reaches an unlabelled row", saved2.get("closeReason") == "BROKER_CLOSE")
check("entry fields are honestly absent, not guessed", saved2.get("entryReasoning") is None)
exp2 = explain.explain_trade(saved2)
check("it still explains (generic entry, known exit code)",
      exp2["entry"] == "Opened." and exp2["exit"] == "Closed at the broker; the "
      "exact trigger was not recorded here.", exp2)

print("\n[7] _ENTRY_META_KEYS: the three new fields survive the "
      "persist/reattach round trip exactly like every other entry* field — "
      "the landmine this tuple's own docstring warns about")
check("entryReasoning is in the tuple", "entryReasoning" in user_loop._ENTRY_META_KEYS)
check("entryRiskUsd is in the tuple", "entryRiskUsd" in user_loop._ENTRY_META_KEYS)
check("entryRiskPct is in the tuple", "entryRiskPct" in user_loop._ENTRY_META_KEYS)
full_pos = {"symbol": "EURUSD", "entryConfidence": 70, "entryReasoning": "x",
           "entryRiskUsd": 1.0, "entryRiskPct": 2.0, "openedAt": "2026-01-01 00:00:00"}
meta = user_loop._entry_meta(full_pos)
check("_entry_meta keeps the new fields", meta.get("entryReasoning") == "x"
      and meta.get("entryRiskUsd") == 1.0 and meta.get("entryRiskPct") == 2.0, meta)
user_loop._persist_entry_meta(uid, {"eurusd": meta})
reloaded = user_loop._load_entry_meta(uid)
check("they survive a persist/reload round trip",
      reloaded.get("eurusd", {}).get("entryReasoning") == "x", reloaded)

print("\n[8] every close site in user_loop.py sets a recognised closeReason "
      "(a literal code, or the dynamic `hit` value which is always "
      "STOP_LOSS/TAKE_PROFIT) — a static source scan so a future close "
      "path cannot silently skip this")
src = Path(ROOT, "apex", "user_loop.py").read_text()
import re
literal_codes = set(re.findall(r'"([A-Z_]+)"', "\n".join(
    line for line in src.splitlines() if "closeReason" in line)))
check("at least the ten known literal codes are present",
      literal_codes >= {"BROKER_CLOSE", "PROTECTIVE_STOP", "WEEKEND_FLATTEN",
                        "NEWS_EXIT", "SAFETY_CLOSE", "STRATEGY_EXIT",
                        "MANUAL", "EMERGENCY_STOP"}, literal_codes)
check("every literal code used is one explain._CLOSE_CODES recognises",
      literal_codes <= set(explain._CLOSE_CODES), literal_codes - set(explain._CLOSE_CODES))
check("the dynamic `hit` close site is present",
      '"closeReason": hit' in src)
check("`hit` can only ever be STOP_LOSS or TAKE_PROFIT at that site",
      'hit = "STOP_LOSS"' in src and 'hit = "TAKE_PROFIT"' in src)

print("\n[9] trades_read._trade() carries the explanation through to the "
      "API row, built from the journal's decision fields and the broker "
      "deal's own side")
deal = {"positionId": "99", "symbol": "EURUSD", "side": "SELL", "units": 1000,
        "entry": 1.2, "exit": 1.19, "net": 42.0, "gross": 44.0, "swap": 0.0,
        "commission": -2.0, "openedAt": 1_700_000_000, "closedAt": 1_700_003_600,
        "durationS": 3600}
journal_by_pos = {"99": {
    "strategyId": "mean_reversion", "slPips": 12, "tpPips": 24,
    "regime": "ranging", "confidence": 65,
    "entryReasoning": "Price tagged the upper band.",
    "entryRiskUsd": 20.0, "entryRiskPct": 0.8, "closeReason": "TAKE_PROFIT",
}}
api_row = trades_read._trade(deal, journal_by_pos)
check("the row carries an explanation", "explanation" in api_row)
check("it uses the DEAL's side (SELL -> short), not a stale journal one",
      api_row["explanation"]["entry"].startswith("Opened short"), api_row["explanation"])
check("it resolves the close code", api_row["explanation"]["exit"] == "Closed at its take-profit target.")
no_journal = trades_read._trade({**deal, "positionId": "100", "side": None}, {})
check("a deal the engine never opened (no journal row) still gets a "
      "generic, non-crashing explanation",
      no_journal["explanation"]["entry"] == "Opened." and no_journal["explanation"]["exit"] is None,
      no_journal["explanation"])

print(f"\n{'ALL PASSED' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
