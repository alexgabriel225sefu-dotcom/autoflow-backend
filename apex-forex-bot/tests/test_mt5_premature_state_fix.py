"""MT5's own honest "not yet" (place_order()/close_position() returning
{"status": "QUEUED"}) must not be recorded as a confirmed fill or close.

Codex's P1 review of PR #6 at `0a24d59`: "`place_order()` returns QUEUED
(mt5_bridge.py:768-775), but manual paths persist an open/closed result
before broker confirmation (user_loop.py:6342-6350, 6461-6465). Keep PENDING
until ACK plus position/deal reconciliation."

This mirrors tests/test_approve_outcome_honesty.py's harness (same bug
shape, same fix shape: look at what the broker actually said instead of
assuming the call that reached it succeeded) but for MT5's QUEUED status on
both force_trade (open) and force_close.

Run: python3 tests/test_mt5_premature_state_fix.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5pending-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' — ' + detail) if detail else ''}")
        print(f"  FAIL {name} {detail}")


from apex import gates as GATES                             # noqa: E402
from apex import user_loop as UL                            # noqa: E402
from apex import user_store                                 # noqa: E402

USER = "ffffffff-7777-4777-8777-ffffffffffff"
_REAL_CFG = UL._make_broker({"paper": True})[1]
_CANDLES = [{"open": 1.0920, "high": 1.0940, "low": 1.0910, "close": 1.0930,
             "time": 1_700_000_000 + i * 300} for i in range(60)]


class _MT5LikeBroker:
    """Answers the way MT5Broker actually does: QUEUED, never a synchronous
    fill/close confirmation."""

    def __init__(self):
        self.calls = []

    def get_candles(self, sym, tf, n):
        return _CANDLES[-int(n):]

    def get_bid_ask(self, sym):
        return 1.0929, 1.0931

    def get_balance(self):
        return 10_000.0

    def get_open_position(self, sym=None):
        return None

    def place_order(self, side, units, sym, sl=None, tp=None, client_order_id=None):
        self.calls.append(("place", side, units, sym, sl, tp))
        return {"status": "QUEUED"}

    def close_position(self, sym, client_order_id=None):
        self.calls.append(("close", sym))
        return {"status": "QUEUED"}


ALL = []


def run_open(symbol="EURUSD"):
    saved = {n: getattr(UL, n) for n in
             ("_make_broker", "_persist_open_position", "get_dash",
              "_alert_fn_for")}
    _ent = GATES.live_entitlement
    persisted = []
    ALL.clear()
    br = _MT5LikeBroker()
    user_store.save(USER, {"id": USER, "paper": True})
    try:
        UL._make_broker = lambda user, user_id=None: (br, _REAL_CFG)

        def _rec(uid, cfg, pos):
            ALL.append(pos)
            if pos and not pos.get("pending"):
                persisted.append(pos)
        UL._persist_open_position = _rec
        UL.get_dash = lambda uid: {}
        UL._alert_fn_for = lambda uid, fn: (lambda u, payload: None)
        GATES.live_entitlement = lambda uid, u=None: ("allowed", "stubbed")
        out = UL.force_trade(USER, "BUY", symbol=symbol, lots=0.01,
                             sl_override=1.0900, tp_override=1.0960,
                             origin="manual", intent_id="manual-test-open")
    finally:
        for name, fn in saved.items():
            setattr(UL, name, fn)
        GATES.live_entitlement = _ent
    return out, persisted, br


print("\n[1] a QUEUED open is not reported as placed")
out, persisted, br = run_open("EURUSD")
check("the broker was actually called", len(br.calls) == 1, str(br.calls))
check("the answer says pending, not a bare ok-and-done",
      out.get("ok") is True and out.get("pending") is True, str(out))
check("NOTHING is persisted as a confirmed open position",
      not persisted,
      f"{persisted} — the dashboard would show a filled trade nobody has "
      f"confirmed happened")
check("the only write was the pre-send pending intent — nothing promoted it",
      len(ALL) == 1 and ALL[0].get("pending") is True, str(ALL))
check("the requested sl/tp are reported back for the caller's own reference, "
      "not asserted as broker-confirmed",
      out.get("sl") == 1.09 and out.get("tp") == 1.096, str(out))


def run_close(symbol="GBPUSD"):
    saved_mb = UL._make_broker
    saved_pop = UL._persist_open_position
    _ent = GATES.live_entitlement
    writes = []
    br = _MT5LikeBroker()
    open_pos = {"side": "BUY", "entryPrice": 1.2500, "symbol": symbol,
               "units": 10_000, "stopLoss": 1.2400, "takeProfit": 1.2700,
               "openedAt": "2026-01-01 00:00:00"}
    user_store.save(USER, {"id": USER, "paper": True})
    with UL._lock:
        UL._loops[USER] = {"dash": {"openPosition": dict(open_pos)}}
    try:
        UL._make_broker = lambda user, user_id=None: (br, _REAL_CFG)
        UL._persist_open_position = lambda uid, cfg, pos: writes.append(pos)
        GATES.live_entitlement = lambda uid, u=None: ("allowed", "stubbed")
        out = UL.force_close(USER, origin="manual", intent_id="manual-test-close")
        with UL._lock:
            still_there = (UL._loops.get(USER, {}).get("dash", {})
                          .get("openPosition"))
    finally:
        UL._make_broker = saved_mb
        UL._persist_open_position = saved_pop
        GATES.live_entitlement = _ent
        with UL._lock:
            UL._loops.pop(USER, None)
    return out, writes, br, still_there


print("\n[2] a QUEUED close is not reported as closed, and the position "
      "stays on the dashboard rather than vanishing")
out, writes, br, _still_there = run_close("AUDUSD")
check("the broker was actually asked to close", len(br.calls) == 1, str(br.calls))
check("the answer says pending, not a bare ok-and-closed",
      out.get("ok") is True and out.get("pending") is True, str(out))
check("the open-position snapshot was NEVER cleared — the EA's own sync is "
      "what will actually clear it once the close confirms",
      writes == [], str(writes))
check("and the in-memory dashboard still shows the position open, not a "
      "fabricated flat/closed state",
      _still_there is not None and _still_there.get("symbol") == "AUDUSD",
      str(_still_there))

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 premature-state checks passed.")
