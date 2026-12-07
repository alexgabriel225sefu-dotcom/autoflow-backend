"""Lot sizing must floor to the broker's lot step, never round-to-nearest —
rounding up, even by 0.01 lots, can push an already risk-approved order's
real risk past the target it was sized for. Found reviewing Codex's MT5
broker-aware-UI work: 1% of a $1,701 balance with a 10-pip stop sizes to
about 0.197 lots (~$17 of risk); round()-to-nearest gave 0.2 lots, which on
that stop and pip value is closer to $20 — about 18% over target on every
trade that sizing produced.

Run: python3 tests/test_mt5_lot_floor.py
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

try:
    tok = mb.generate_secret("floor-user")
    broker = mb.MT5Broker(types.SimpleNamespace(USER_ID="floor-user"))
    sync_body = (
        f"SECRET={tok}\nSESSION=s\nINSTALL=i\nLOGIN=123456\nSERVER=demo-server-1\n"
        "SYMBOL=EURUSD\nBID=1.0850\nASK=1.0852\nBALANCE=1701\nEQUITY=1701\nMODE=DEMO\n"
        "SPEC=100000|0.01|0.01|50|5\nPOSITION=NONE\n")
    mb.handle_sync(sync_body)

    print("\n1. 19,700 units (0.197 lots) floors to 0.19, not 0.20")
    broker.place_order("BUY", 19_700, "EURUSD", sl=1.07, tp=1.10)
    cmds = mb._state_for("floor-user")["commands"]
    check("exactly one command queued", len(cmds) == 1, cmds)
    lots = float(cmds[0]["line"].split("|")[3])
    check("floored to 0.19 lots, never rounded up to 0.20",
          abs(lots - 0.19) < 1e-9, lots)

    print("\n2. a size that floors to exactly a whole cent of a lot is unaffected")
    broker.place_order("SELL", 15_000, "EURUSD", sl=1.07, tp=1.10)
    cmds2 = [c for c in mb._state_for("floor-user")["commands"] if c["id"] != cmds[0]["id"]]
    check("exactly one new command", len(cmds2) == 1, cmds2)
    lots2 = float(cmds2[0]["line"].split("|")[3])
    check("0.15 lots exactly, unchanged by flooring",
          abs(lots2 - 0.15) < 1e-9, lots2)

    print("\n3. below the 0.01 floor still clamps up to the minimum, not down to zero")
    broker.place_order("BUY", 100, "EURUSD", sl=1.07, tp=1.10)
    cmds3 = [c for c in mb._state_for("floor-user")["commands"]
             if c["id"] not in (cmds[0]["id"], cmds2[0]["id"])]
    check("exactly one new command", len(cmds3) == 1, cmds3)
    lots3 = float(cmds3[0]["line"].split("|")[3])
    check("clamped to the 0.01 floor, not floored to 0.00",
          abs(lots3 - 0.01) < 1e-9, lots3)

finally:
    store.restore()

print(f"\n{'ALL PASSED' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
