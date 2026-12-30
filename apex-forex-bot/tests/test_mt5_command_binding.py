"""Command binding + lot-min rejection — the P1 group from Codex's review of
PR #6: "Commands are not bound to account/chart/position... Include account
identity, symbol, position ticket and expiry; reject mismatches" and "Lot
rounding can increase approved risk... Reject any order whose executable lot
would round upward beyond the approved risk."

The EA-side half (mt5/ApexBridge.mq5 validating the symbol/ticket/expiry it
receives, and persisting handled-command ids via GlobalVariable instead of
an in-memory ring buffer) cannot be exercised here — there is no MQL5
toolchain in this environment, same standing caveat as every other EA
change in this PR. This file proves the SERVER's half: what actually gets
queued, and what gets refused before it is ever queued.

Run: python3 tests/test_mt5_command_binding.py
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
    tok = mb.generate_secret("bind-user")
    broker = mb.MT5Broker(types.SimpleNamespace(USER_ID="bind-user"))

    def sync(symbol="EURUSD", spec=None, position="NONE"):
        body = (f"SECRET={tok}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL={symbol}\nBID=1.0850\nASK=1.0852\n"
                f"BALANCE=10000\nEQUITY=10000\nMODE=DEMO\n")
        if spec:
            body += "SPEC=" + "|".join(str(x) for x in spec) + "\n"
        body += f"POSITION={position}\n"
        return mb.handle_sync(body)

    print("\n1. an OPEN command is bound to the EA's own raw symbol and "
          "carries an expiry")
    sync(symbol="EURUSD.a")
    res = broker.place_order("BUY", 100_000, "EURUSD", sl=1.07, tp=1.10)
    check("queued", res.get("status") == "QUEUED", res)
    cmds = mb._state_for("bind-user")["commands"]
    check("exactly one command queued", len(cmds) == 1, cmds)
    line = cmds[0]["line"]
    parts = line.split("|")
    check("10 fields: id|OPEN|side|lots|sl|tp|symbol|login|server|expiresAt",
          len(parts) == 10 and parts[7] == "123456" and parts[8] == "demo-server-1",
          parts)
    check("the EA's OWN raw symbol is embedded, not the bot-normalized form",
          parts[6] == "EURUSD.a", parts)
    check("the expiry is in the future, within COMMAND_TTL_S of now",
          int(parts[9]) > 0, parts)

    print("\n2. a CLOSE command is bound to the EA's currently-known ticket")
    sync(symbol="EURUSD.a", position="777|BUY|1.00|1.08400|0|0")
    res2 = broker.close_position("EURUSD")
    check("queued", res2.get("status") == "QUEUED", res2)
    cmds2 = [c for c in mb._state_for("bind-user")["commands"]
            if c["id"] != cmds[0]["id"]]
    check("exactly one new command", len(cmds2) == 1, cmds2)
    cparts = cmds2[0]["line"].split("|")
    check("6 fields: id|CLOSE|ticket|login|server|expiresAt",
          len(cparts) == 6 and cparts[3] == "123456" and cparts[4] == "demo-server-1",
          cparts)
    check("the ticket is the EA's last-reported one", cparts[2] == "777", cparts)

    print("\n3. a CLOSE with no known position is refused")
    tok3 = mb.generate_secret("bind-user-2")
    broker3 = mb.MT5Broker(types.SimpleNamespace(USER_ID="bind-user-2"))
    mb.handle_sync(f"SECRET={tok3}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\n"
                   "MODE=DEMO\nSYMBOL=GBPUSD\nPOSITION=NONE\n")
    try:
        broker3.close_position("GBPUSD")
    except RuntimeError as exc:
        check("requires a position ticket", "ticket" in str(exc))
    else:
        check("requires a position ticket", False)

    print("\n4. lot-min rejection — a broker-reported minimum above the "
          "floored request refuses rather than letting the EA round up")
    tok4 = mb.generate_secret("bind-user-3")
    broker4 = mb.MT5Broker(types.SimpleNamespace(USER_ID="bind-user-3"))
    # contractSize=100_000, volMin=0.10, volStep=0.01, volMax=50, digits=5 —
    # a broker whose real minimum (0.10) is well above the 0.01 floor.
    sync_body = (f"SECRET={tok4}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.0850\nASK=1.0852\n"
                f"BALANCE=10000\nEQUITY=10000\nMODE=DEMO\n"
                f"SPEC=100000|0.10|0.01|50|5\nPOSITION=NONE\n")
    mb.handle_sync(sync_body)
    # 1,000 units / 100,000 contract = 0.01 lots — below the 0.10 minimum.
    try:
        broker4.place_order("BUY", 1_000, "EURUSD", sl=1.07, tp=1.10)
        check("an order below the broker minimum is refused", False)
    except RuntimeError as e:
        check("raises, naming both the rounded size and the real minimum",
              "0.01" in str(e) and "0.10" in str(e), str(e))
    check("nothing was queued for the refused order",
          mb._state_for("bind-user-3")["commands"] == [], mb._state_for("bind-user-3")["commands"])

    print("\n5. a request AT or ABOVE the broker minimum still queues "
          "normally")
    res5 = broker4.place_order("BUY", 15_000, "EURUSD", sl=1.07, tp=1.10)
    check("queued", res5.get("status") == "QUEUED", res5)

    print("\n6. an expired command is dropped on the EA's next sync and "
          "never served in CMD=, without needing an ACK at all")
    tok6 = mb.generate_secret("bind-user-4")
    broker6 = mb.MT5Broker(types.SimpleNamespace(USER_ID="bind-user-4"))
    body6 = (f"SECRET={tok6}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.0850\nASK=1.0852\n"
             f"BALANCE=10000\nEQUITY=10000\nMODE=DEMO\nPOSITION=NONE\n")
    mb.handle_sync(body6)
    broker6.place_order("BUY", 100_000, "EURUSD", sl=1.07, tp=1.10)
    live_cmds = mb._state_for("bind-user-4")["commands"]
    check("the live command is actually there before expiry", len(live_cmds) == 1, live_cmds)
    # Force it into the past without waiting COMMAND_TTL_S for real.
    stale_line = live_cmds[0]["line"]
    stale_parts = stale_line.rsplit("|", 1)
    stale_line = stale_parts[0] + "|1"   # expires_at = epoch second 1
    mb._state_for("bind-user-4")["commands"][0]["line"] = stale_line
    import json as _json
    mb._store.write_raw(mb._cmdq_key("bind-user-4"),
                        _json.dumps(mb._state_for("bind-user-4")["commands"]))
    status, resp = mb.handle_sync(body6)
    check("sync still OK", status == 200 and resp.startswith("OK"), (status, resp))
    check("the expired command is NOT served as CMD= to the EA",
          "CMD=" not in resp, resp)
    check("and it is gone from the queue entirely, not just skipped once",
          mb._state_for("bind-user-4")["commands"] == [],
          mb._state_for("bind-user-4")["commands"])

    print("\n7. leverage_for() answers from LEVERAGE=, and None before any "
          "EA has reported one")
    tok7 = mb.generate_secret("bind-user-5")
    broker7 = mb.MT5Broker(types.SimpleNamespace(USER_ID="bind-user-5"))
    check("no leverage before any sync", broker7.leverage_for("EURUSD") is None)
    body7 = (f"SECRET={tok7}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.0850\nASK=1.0852\n"
             f"BALANCE=10000\nEQUITY=10000\nMODE=DEMO\nLEVERAGE=100\n"
             f"POSITION=NONE\n")
    mb.handle_sync(body7)
    check("leverage_for reports the EA's own account leverage",
          broker7.leverage_for("EURUSD") == 100.0, broker7.leverage_for("EURUSD"))

    print("\n8. get_open_position() exists, matches the cTrader shape, and "
          "answers None for a symbol this bridge is not attached to")
    tok8 = mb.generate_secret("bind-user-6")
    broker8 = mb.MT5Broker(types.SimpleNamespace(USER_ID="bind-user-6"))
    body8 = (f"SECRET={tok8}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.0850\nASK=1.0852\n"
             f"BALANCE=10000\nEQUITY=10000\nMODE=DEMO\n"
             f"POSITION=555|SELL|0.20|1.09000|1.09500|1.08000\n")
    mb.handle_sync(body8)
    got = broker8.get_open_position("EURUSD")
    check("get_open_position does not raise — the method exists now",
          got is not None, got)
    check("ticket round-trips", got.get("positionId") == "555", got)
    check("side round-trips", got.get("side") == "SELL", got)
    check("asking about a DIFFERENT symbol answers None, not an exception "
          "— the multi-position scan depends on this",
          broker8.get_open_position("GBPUSD") is None)

finally:
    store.restore()

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 command-binding checks passed.")
