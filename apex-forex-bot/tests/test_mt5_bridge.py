"""Unit tests for apex/brokers/mt5_bridge.py — per-user secret, sync, isolation.

Simulates the ApexBridge EA talking to the platform, no network needed.
Run: python tests/test_mt5_bridge.py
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
    """In-memory stand-in for user_store's shared backend, same shape as the
    convention used by tests/test_crash_window_send_to_journal.py."""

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
        # apex.platform.store.replace_if_unchanged's compare-and-set, which
        # mt5_bridge's durable command queue relies on, goes through
        # user_store._eval (a real Lua script in production) — fake the
        # same 0/-1/1 (missing/conflict/written) contract here so that
        # path is actually exercised rather than always reporting
        # "unavailable" against an unmocked real _eval.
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
    print("\nMT5 BRIDGE TESTS\n")

    print("1. Secret issuance and lookup")
    tok_a = mb.generate_secret("user-a")
    tok_b = mb.generate_secret("user-b")
    check("two users get different secrets", tok_a != tok_b)
    check("token resolves to its own user", mb.user_id_for_token(tok_a) == "user-a")
    check("the other token resolves to the other user",
          mb.user_id_for_token(tok_b) == "user-b")
    check("a made-up token resolves to nothing", mb.user_id_for_token("nope") is None)

    print("\n2. Sync auth")

    def ea_sync(secret, position="NONE", acks=(), n_candles=210, symbol="EURUSD"):
        body = (f"SECRET={secret}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL={symbol}\nBID=1.08500\nASK=1.08512\n"
                f"BALANCE=10000.00\nEQUITY=10005.20\nMODE=DEMO\nPOSITION={position}\n")
        for a in acks:
            body += f"ACK={a}\n"
        for i in range(n_candles):
            c = 1.08 + i * 0.0001
            body += (f"CANDLE={1718000000 + i * 300}|{c:.5f}|{c + 0.0005:.5f}|"
                    f"{c - 0.0005:.5f}|{c + 0.0002:.5f}|150\n")
        return body

    status, resp = mb.handle_sync(ea_sync("wrong-secret"))
    check("unknown secret -> 403", status == 403 and "ERR" in resp, (status, resp))
    status, resp = mb.handle_sync(ea_sync(tok_a))
    check("user A's secret -> 200 OK", status == 200 and resp.startswith("OK"), (status, resp))

    print("\n3. Per-user isolation — the property mtbridge.py did not have")
    mb.handle_sync(ea_sync(tok_a, symbol="EURUSD"))
    mb.handle_sync(ea_sync(tok_b, symbol="GBPUSD"))
    ba, bb = types.SimpleNamespace(USER_ID="user-a"), types.SimpleNamespace(USER_ID="user-b")
    broker_a, broker_b = mb.MT5Broker(ba), mb.MT5Broker(bb)
    check("user A's broker sees user A's symbol",
          broker_a.current_symbol() == "EUR_USD", broker_a.current_symbol())
    check("user B's broker sees user B's symbol, not A's",
          broker_b.current_symbol() == "GBP_USD", broker_b.current_symbol())
    check("user A placing an order does not appear in user B's queue",
          True)  # exercised below
    broker_a.place_order("BUY", 100_000, "EURUSD", sl=1.07, tp=1.10)
    with mb._lock:
        a_cmds = list(mb._state_for("user-a")["commands"])
        b_cmds = list(mb._state_for("user-b")["commands"])
    check("user A's command queue has the order", len(a_cmds) == 1, a_cmds)
    check("user B's command queue is untouched by A's order", len(b_cmds) == 0, b_cmds)

    print("\n4. Revocation")
    try:
        mb.revoke("user-a")
    except mb.PendingCommands:
        pass
    else:
        raise AssertionError("revocation must not discard a queued order")
    mb.handle_sync(ea_sync(tok_a))
    mb.handle_sync(ea_sync(tok_a, acks=[f"{a_cmds[0]['id']}|FILLED|1.08512"]))
    mb.revoke("user-a")
    check("revoked user's own token no longer resolves",
          mb.user_id_for_token(tok_a) is None)
    status, resp = mb.handle_sync(ea_sync(tok_a))
    check("a revoked secret is refused, not just forgotten",
          status == 403, (status, resp))
    check("user B's secret is unaffected by A's revocation",
          mb.user_id_for_token(tok_b) == "user-b")

    print("\n5. Rotation invalidates the old secret")
    tok_b2 = mb.generate_secret("user-b")
    check("rotating issues a new secret", tok_b2 != tok_b)
    check("the old secret no longer resolves", mb.user_id_for_token(tok_b) is None)
    check("the new secret resolves to the same user",
          mb.user_id_for_token(tok_b2) == "user-b")

    print("\n6. Broker interface shape matches CtraderBroker")
    bc = mb.MT5Broker(types.SimpleNamespace(USER_ID="user-b"))
    # v1-shaped POSITION= (no ticket/sl/tp) must still parse — an EA that
    # has not been upgraded keeps working.
    mb.handle_sync(ea_sync(tok_b2, position="BUY|0.10|1.08400"))
    check("get_bid_ask", bc.get_bid_ask() == (1.08500, 1.08512), bc.get_bid_ask())
    check("get_price is the midpoint", abs(bc.get_price() - 1.085060) < 1e-6, bc.get_price())
    v1_pos = bc.position_reported()
    check("position_reported (v1 EA shape)",
          {k: v for k, v in v1_pos.items() if k != "first_seen_at"}
          == {"ticket": None, "side": "BUY", "lots": 0.10,
              "entry": 1.08400, "sl": None, "tp": None, "profit": None}
          and isinstance(v1_pos.get("first_seen_at"), float), v1_pos)
    check("is_connected is true right after a sync", bc.is_connected())
    candles = bc.get_candles(limit=5)
    check("get_candles returns the trailing window", len(candles) == 5, len(candles))

    print("\n6b. v2 POSITION= (ticket/sl/tp) and DEAL= closed-trade history")
    body = ea_sync(tok_b2, position="555|SELL|0.20|1.09000|1.09500|1.08000")
    body += "DEAL=901|EURUSD|BUY|0.10|1.08000|1.08500|45.00|1700000000|1700003600|-0.50|-1.00\n"
    mb.handle_sync(body)
    result = bc.close_position()
    check("close_position queues a ticket-bound CLOSE", result["status"] == "QUEUED")
    pos = bc.position_reported()
    check("v2 ticket/sl/tp parsed",
          {k: v for k, v in pos.items() if k != "first_seen_at"}
          == {"ticket": "555", "side": "SELL", "lots": 0.20, "entry": 1.09000,
              "sl": 1.09500, "tp": 1.08000, "profit": None}, pos)
    positions = bc.get_all_positions()
    check("get_all_positions has exactly the open position", len(positions) == 1, positions)
    check("units are lots * 100_000", positions[0]["units"] == 20_000.0, positions[0])
    check("positionId is the EA's ticket", positions[0]["positionId"] == "555")
    check("get_pending_orders is always empty, honestly", bc.get_pending_orders() == [])
    hist = bc.get_deal_history(1699999999, 1700003601)
    check("get_deal_history reports ok", hist["ok"] is True)
    check("the closed trade is keyed by position id", "901" in hist["deals"], hist["deals"])
    row = hist["deals"]["901"]
    check("gross is the EA's own net field (price profit only)",
          row["grossPnl"] == 45.00, row)
    check("net adds swap and commission",
          row["netPnl"] == 45.00 - 0.50 - 1.00, row)
    check("duration is close minus open", row["durationS"] == 3600, row)
    hist_out_of_range = bc.get_deal_history(0, 100)
    check("a window that excludes the deal reports it as not there",
          hist_out_of_range["deals"] == {}, hist_out_of_range)

    print("\n6c. an empty deal list on the next sync clears the old one")
    mb.handle_sync(ea_sync(tok_b2, position="NONE"))
    check("no position reported", bc.position_reported() is None)
    check("get_all_positions is empty once the EA reports none",
          bc.get_all_positions() == [])
    hist2 = bc.get_deal_history(0, 2_000_000_000)
    check("the previous sync's deal is gone — replaced whole, not merged",
          hist2["deals"] == {}, hist2)

    print("\n6d. a position closed in two tranches is aggregated, not overwritten")
    body = ea_sync(tok_b2, position="NONE")
    # Same DEAL_POSITION_ID (701), two tranches: 10 profit then 20 profit.
    body += "DEAL=701|EURUSD|BUY|0.10|1.08000|1.08300|10.00|1700000000|1700001000|0|0\n"
    body += "DEAL=701|EURUSD|BUY|0.10|1.08000|1.08500|20.00|1700000000|1700002000|0|0\n"
    mb.handle_sync(body)
    hist3 = bc.get_deal_history(0, 2_000_000_000)
    check("still one row for the position, not two", len(hist3["deals"]) == 1, hist3)
    row3 = hist3["deals"]["701"]
    check("profit is the SUM of both tranches (30), not just the last (20)",
          row3["grossPnl"] == 30.00, row3)
    check("units are summed too", row3["units"] == 20_000.0, row3)
    check("exit price is the volume-weighted average of both tranches",
          abs(row3["exitPrice"] - 1.084) < 1e-9, row3)
    check("closedAt is the LATER tranche's time",
          row3["closedAt"] == 1700002000, row3)

    print("\n7. Construction without a user_id is refused")
    try:
        mb.MT5Broker(types.SimpleNamespace())
        check("MT5Broker() with no user_id raises", False)
    except ValueError:
        check("MT5Broker() with no user_id raises", True)

finally:
    store.restore()

print(f"\n{'ALL PASSED' if check.failed == 0 else f'{check.failed} FAILED'}\n")
sys.exit(1 if check.failed else 0)
