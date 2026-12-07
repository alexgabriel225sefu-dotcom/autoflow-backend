"""Unit tests for MT5Broker.get_positions_pnl and min_units.

Simulates the ApexBridge EA talking to the platform, no network needed.
Run: python tests/test_mt5_positions_pnl.py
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


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"  [{status}] {label}")
    if not condition:
        print(f"      got: {detail}")
        check.failed += 1


check.failed = 0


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

try:
    print("\nMT5 get_positions_pnl / min_units TESTS\n")

    tok = mb.generate_secret("pnl-user")

    def ea_sync(secret, position="NONE", n_candles=20, extra=""):
        body = (f"SECRET={secret}\nSESSION=s\nINSTALL=i\nLOGIN=123456\n"
                f"SERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.08500\nASK=1.08512\n"
                f"BALANCE=10000.00\nEQUITY=10005.20\nMODE=DEMO\nPOSITION={position}\n")
        body += extra
        for i in range(n_candles):
            c = 1.08 + i * 0.0001
            body += (f"CANDLE={1718000000 + i * 300}|{c:.5f}|{c + 0.0005:.5f}|"
                    f"{c - 0.0005:.5f}|{c + 0.0002:.5f}|150\n")
        return body

    broker = mb.MT5Broker(types.SimpleNamespace(USER_ID="pnl-user"))

    print("1. No open position -> {}")
    mb.handle_sync(ea_sync(tok, position="NONE"))
    check("empty dict when flat", broker.get_positions_pnl() == {}, broker.get_positions_pnl())

    print("2. Position reported, but no profit field (pre-2.19 EA) -> {}")
    mb.handle_sync(ea_sync(tok, position="5001|BUY|0.20|1.08500|1.08300|1.08900"))
    check("empty dict when the EA hasn't reported profit yet",
          broker.get_positions_pnl() == {}, broker.get_positions_pnl())

    print("3. Position with profit reported -> {ticket: profit}")
    mb.handle_sync(ea_sync(tok, position="5001|BUY|0.20|1.08500|1.08300|1.08900|12.34"))
    check("ticket/profit pair returned",
          broker.get_positions_pnl() == {"5001": 12.34}, broker.get_positions_pnl())

    print("4. A later sync with an updated profit replaces the old figure")
    mb.handle_sync(ea_sync(tok, position="5001|BUY|0.20|1.08500|1.08300|1.08900|-3.21"))
    check("profit reflects the latest sync, not the first",
          broker.get_positions_pnl() == {"5001": -3.21}, broker.get_positions_pnl())

    print("5. Position closes -> back to {}")
    mb.handle_sync(ea_sync(tok, position="NONE"))
    check("empty dict again once flat",
          broker.get_positions_pnl() == {}, broker.get_positions_pnl())

    print("6. Paper trading always answers {}")
    cfg.PAPER_TRADING = True
    try:
        mb.handle_sync(ea_sync(tok, position="5001|BUY|0.20|1.08500|1.08300|1.08900|12.34"))
        check("paper mode short-circuits to {} regardless of EA state",
              broker.get_positions_pnl() == {}, broker.get_positions_pnl())
    finally:
        cfg.PAPER_TRADING = False

    print("\n7. min_units — no SPEC= reported yet returns None (PR #243's "
          "established contract: unknown minimum, not a raise)")
    tok2 = mb.generate_secret("minlot-user")
    broker2 = mb.MT5Broker(types.SimpleNamespace(USER_ID="minlot-user"))
    mb.handle_sync(ea_sync(tok2, position="NONE"))
    check("min_units() without SPEC= returns None",
          broker2.min_units() is None)

    print("8. min_units — with SPEC=, lots * contract size")
    mb.handle_sync(ea_sync(tok2, position="NONE",
                            extra="SPEC=100000|0.01|0.02|500|5\n"))
    units = broker2.min_units()
    check("0.01 lot * 100,000 contract = 1,000 units",
          abs(units - 1000.0) < 1e-6, units)

finally:
    store.restore()

print(f"\n{'ALL PASSED' if check.failed == 0 else f'{check.failed} FAILED'}\n")
sys.exit(1 if check.failed else 0)
