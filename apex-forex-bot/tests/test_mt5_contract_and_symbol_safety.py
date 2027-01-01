"""The three P1s Codex's review of the first MT5 cut found, each closed here:

1. UNITS_PER_LOT=100_000 was applied to every instrument, including metals —
   XAUUSD 0.50 lot was reported as 50,000 units and sized the same way in
   reverse for orders. A 2.10+ EA now reports SPEC= (the broker's own
   SYMBOL_TRADE_CONTRACT_SIZE/volume rules), and every lots<->units
   conversion uses it. The legacy constant is now a fallback for a
   not-yet-upgraded EA only, never a universal assumption.
2. The candles contract was dishonest: a request for the wrong symbol, the
   wrong timeframe, or an anchored historical window all silently answered
   with the EA's live window as if it were a match. All three now refuse.
3. mt5_link.activate() making MT5 the account's active broker is covered by
   tests/test_mt5_connect_api.py instead — this file is about the broker
   object's own conversions and refusals, not the activation gate.

Run: python3 tests/test_mt5_contract_and_symbol_safety.py
"""
import os
import sys
import types

os.environ["PAPER_TRADING"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")

from apex import config as cfg  # noqa: E402
from apex import user_store  # noqa: E402

cfg.PAPER_TRADING = False

_fails = []


def check(label, condition, detail=""):
    if condition:
        print(f"  [PASS] {label}")
    else:
        print(f"  [FAIL] {label}")
        if detail:
            print(f"      got: {detail}")
        _fails.append(label)


class MemStore:
    def __init__(self):
        self.kv = {}
        self.users = {}

    def install(self):
        self.saved = {n: getattr(user_store, n) for n in (
            "load", "update", "get_blob_strict", "set_blob", "set_blob_nx", "del_blob",
            "_eval", "_USE_REDIS", "claim_value", "release_claim")}
        user_store._USE_REDIS = True
        def claim(key, owner, ttl_s):
            if key in self.transition_claims:
                return False
            self.transition_claims[key] = owner
            return True

        def release(key, owner):
            if self.transition_claims.get(key) != owner:
                return False
            del self.transition_claims[key]
            return True

        self.transition_claims = {}
        user_store.claim_value = claim
        user_store.release_claim = release
        user_store.load = lambda uid: dict(self.users.get(str(uid), {}))
        user_store.update = (lambda uid, patch, **k:
                             self.users.setdefault(str(uid), {}).update(patch) or True)
        user_store.get_blob_strict = lambda k: self.kv.get(k)
        user_store.set_blob = lambda k, v, ttl_s=None: self.kv.__setitem__(k, v) or True
        user_store.set_blob_nx = lambda k, v: (False if k in self.kv else (self.kv.__setitem__(k, v) or True))
        user_store.del_blob = lambda k: (1 if self.kv.pop(k, None) is not None else 0)

        def _fake_eval(script, keys, args):
            key = keys[0]
            expected, new = args[0], args[1]
            cur = self.kv.get(key)
            if cur is None:
                return 0
            if cur != expected:
                return -1
            self.kv[key] = new
            return 1
        user_store._eval = _fake_eval

    def restore(self):
        for n, f in self.saved.items():
            setattr(user_store, n, f)


store = MemStore()
store.install()

from apex.brokers import mt5_bridge as mb  # noqa: E402
from mt5_clock import confirmed
confirmed(mb)

try:
    print("\n1. account_mode() is never guessed")
    tok = mb.generate_secret("gold-user")
    check("no mode before any sync", mb.account_mode("gold-user") is None)
    broker = mb.MT5Broker(types.SimpleNamespace(USER_ID="gold-user"))

    def sync(symbol="XAUUSD", spec=None, mode="DEMO", position="NONE",
             timeframe=None):
        body = (f"SECRET={tok}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL={symbol}\nBID=2650.00\nASK=2650.30\n"
                f"BALANCE=10000\nEQUITY=10000\nMODE={mode}\n")
        if spec:
            body += "SPEC=" + "|".join(str(x) for x in spec) + "\n"
        if timeframe:
            body += f"TIMEFRAME={timeframe}\n"
        body += f"POSITION={position}\n"
        return mb.handle_sync(body)

    sync(position="NONE")
    check("mode is reported once the EA sends MODE=",
          mb.account_mode("gold-user") == "demo", mb.account_mode("gold-user"))

    print("\n2. without SPEC, the legacy 100_000 constant is the fallback "
          "(correct for FX, acknowledged-wrong for metals until upgraded)")
    sync(symbol="XAUUSD", position="500|BUY|0.50|2650.00|0|0")
    positions = broker.get_all_positions()
    check("falls back to UNITS_PER_LOT without SPEC",
          positions[0]["units"] == 0.50 * mb.UNITS_PER_LOT, positions)

    print("\n3. with SPEC, XAUUSD sizes correctly instead of assuming a 100k lot")
    # A typical MT5 gold contract: 100 troy ounces per lot.
    sync(symbol="XAUUSD", spec=(100, 0.01, 0.01, 50, 2),
         position="500|BUY|0.50|2650.00|0|0")
    positions = broker.get_all_positions()
    check("units are lots * the EA's real contract size, not lots * 100_000",
          positions[0]["units"] == 50.0, positions)

    print("\n4. place_order sizes the reverse conversion with the same contract size")
    res = broker.place_order("BUY", 50.0, "XAUUSD")
    with mb._lock:
        cmd = mb._state_for("gold-user")["commands"][-1]["line"]
    check("50 units / 100 oz-per-lot = 0.50 lots, not 0.0005",
          cmd.split("|")[3] == "0.50", cmd)

    print("\n5. get_deal_history's units use the same real contract size")
    sync(symbol="XAUUSD", spec=(100, 0.01, 0.01, 50, 2), position="NONE")
    body = (f"SECRET={tok}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=XAUUSD\nBID=2650\nASK=2650.3\nBALANCE=10000\n"
            f"EQUITY=10000\nMODE=DEMO\nSPEC=100|0.01|0.01|50|2\nPOSITION=NONE\n"
            f"DEAL=701|XAUUSD|BUY|0.50|2600|2650|2500.00|1700000000|1700003600|0|0\n")
    mb.handle_sync(body)
    hist = broker.get_deal_history(0, 2_000_000_000)
    row = hist["deals"]["701"]
    check("deal units are lots * real contract size (50), not raw lots (0.50)",
          row["units"] == 50.0, row)

    print("\n6. a symbol mismatch is refused, not silently served")
    broker_eu = mb.MT5Broker(types.SimpleNamespace(USER_ID="eu-user"))
    tok_eu = mb.generate_secret("eu-user")
    mb.handle_sync(f"SECRET={tok_eu}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.08\nASK=1.0801\n"
                   f"BALANCE=1000\nEQUITY=1000\nMODE=DEMO\nPOSITION=NONE\n"
                   + "".join(f"CANDLE={1718000000+i*300}|1.08|1.081|1.079|1.0805|100\n"
                             for i in range(5)))
    try:
        broker_eu.get_bid_ask("GBPUSD")
        check("get_bid_ask refuses a different symbol", False)
    except RuntimeError as e:
        check("get_bid_ask refuses a different symbol", "GBPUSD" in str(e), str(e))
    try:
        broker_eu.get_candles("XAUUSD", "5m", 5)
        check("get_candles refuses a different symbol", False)
    except RuntimeError:
        check("get_candles refuses a different symbol", True)
    try:
        broker_eu.place_order("BUY", 1000, "GBPUSD")
        check("place_order refuses a different symbol", False)
    except RuntimeError:
        check("place_order refuses a different symbol", True)
    # The bot-normalised form ("EUR_USD") must NOT be treated as a mismatch
    # against the EA's raw form ("EURUSD") — same instrument, different
    # spelling convention.
    bid, ask = broker_eu.get_bid_ask("EUR_USD")
    check("the bot's own normalised spelling is not a false mismatch",
          (bid, ask) == (1.08, 1.0801), (bid, ask))

    print("\n7. an anchored (historical) candle read is refused, not silently "
          "answered with the live window")
    try:
        broker_eu.get_candles("EUR_USD", "5m", 5, to_ts=1700000000)
        check("to_ts is refused", False)
    except RuntimeError as e:
        check("to_ts is refused", "historical" in str(e) or "anchored" in str(e), str(e))

    print("\n8. a timeframe mismatch is refused once the EA reports one")
    mb.handle_sync(f"SECRET={tok_eu}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.08\nASK=1.0801\n"
                   f"BALANCE=1000\nEQUITY=1000\nMODE=DEMO\nTIMEFRAME=5\n"
                   f"POSITION=NONE\n"
                   + "".join(f"CANDLE={1718000000+i*300}|1.08|1.081|1.079|1.0805|100\n"
                             for i in range(5)))
    try:
        broker_eu.get_candles("EUR_USD", "1h", 5)
        check("a 1h request against a 5-minute chart is refused", False)
    except RuntimeError as e:
        check("a 1h request against a 5-minute chart is refused",
              "5-minute" in str(e) or "minute" in str(e), str(e))
    candles = broker_eu.get_candles("EUR_USD", "5m", 5)
    check("the matching timeframe still works", len(candles) == 5, candles)
    candles = broker_eu.get_candles("EUR_USD", None, 5)
    check("no requested timeframe at all is never refused",
          len(candles) == 5, candles)

finally:
    store.restore()

print(f"\n{'ALL PASSED' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
