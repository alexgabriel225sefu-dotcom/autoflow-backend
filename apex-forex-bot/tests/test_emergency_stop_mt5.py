"""Stop and close all must work on MT5, not only cTrader.

`emergency_stop.run()` (the client's panic button) and the
`emergency/stop` route both used to assume a cTrader `ctid`: the mode
check called `position_close._account_mode`, which only ever looks at the
cTrader link record, and the route fell back to `_selected_ctid_strict`
(cTrader's own "selected account") whenever the client sent no ctid at
all. A client whose active broker is MT5 would hit "closing positions
from here is available only on a demo account" or close against a stale
cTrader selection, even though `position_close.close_demo` itself
(and `MT5Broker.close_position_by_id`) have supported MT5 since the
close-position feature was added.

WHAT THIS FILE CHECKS

* `position_close.account_mode` — the broker-agnostic mode check — routes
  to the MT5 bridge when MT5 is the active broker, and to the existing
  cTrader lookup otherwise.
* `emergency_stop.run()`, with NO `mode_fn` override (i.e. its real
  default), closes positions on an MT5 account exactly like it does on a
  cTrader one.
* The `emergency/stop` route resolves a missing `ctid` to MT5's own
  sentinel when MT5 is active, instead of falling back to a stale/absent
  cTrader selection.

Run: python3 tests/test_emergency_stop_mt5.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-panic-mt5-")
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


from apex.platform import emergency_stop as ES               # noqa: E402
from apex.platform import position_close as PC               # noqa: E402
from apex.platform import broker_read as BR                  # noqa: E402
from apex.platform import mt5_link                            # noqa: E402

USER = "panic-mt5-user"


print("\n[1] position_close.account_mode dispatches on the active broker, "
      "not on ctid alone")


class _FakeMt5Bridge:
    def __init__(self, mode):
        self._mode = mode

    def account_mode(self, uid):
        return self._mode


orig_broker_kind = mt5_link.broker_kind
mt5_link.broker_kind = lambda uid: "mt5"
try:
    import apex.brokers.mt5_bridge as real_mt5_bridge
    orig_account_mode = real_mt5_bridge.account_mode
    real_mt5_bridge.account_mode = lambda uid: "demo"
    try:
        check("the MT5_ACCOUNT_ID sentinel routes to the MT5 bridge",
              PC.account_mode(USER, BR.MT5_ACCOUNT_ID) == "demo")
        check("broker_kind alone (any ctid) also routes to the MT5 bridge "
              "— a stale cTrader ctid must not override the active broker",
              PC.account_mode(USER, "999999") == "demo")
    finally:
        real_mt5_bridge.account_mode = orig_account_mode
finally:
    mt5_link.broker_kind = orig_broker_kind

mt5_link.broker_kind = lambda uid: "ctrader"
try:
    try:
        PC.account_mode(USER, "no-such-account")
        check("with cTrader active, an unknown ctid still goes through the "
              "cTrader lookup and is refused there", False)
    except Exception as e:                                   # noqa: BLE001
        check("with cTrader active, an unknown ctid still goes through the "
              "cTrader lookup and is refused there (no cTrader link at all, "
              "in this bare test user's case)",
              "NOT_CONNECTED" in str(e) or "NO_SUCH_ACCOUNT" in str(e)
              or "not one of the connected" in str(e), str(e))
finally:
    mt5_link.broker_kind = orig_broker_kind


print("\n[2] emergency_stop.run(), with its REAL default mode_fn (no "
      "override), closes positions on MT5 exactly like on cTrader")


class Mt5World:
    """Same shape as test_emergency_stop.py's World, but exercised through
    the real position_close.account_mode dispatcher instead of a mode_fn
    override — this is what the route actually calls in production."""

    def __init__(self, positions=2):
        self.open = [{"positionId": 500 + i, "symbol": "EURUSD", "side": "SELL"}
                     for i in range(positions)]
        self.log = []

    def stopper(self, uid):
        self.log.append("stop")
        return {"stopped": True, "alreadyStopped": False}

    def opener(self, uid, ctid=None, connection_fn=None, broker_fn=None):
        world = self

        class B:
            def get_all_positions(self_inner):
                world.log.append("read")
                return list(world.open)

        return B(), {}

    def closer(self, uid, *, ctid, position_id):
        self.log.append(f"close:{position_id}")
        self.open = [p for p in self.open if str(p["positionId"]) != position_id]
        return {"status": "FILLED", "sentence": "Closed."}


mt5_link.broker_kind = lambda uid: "mt5"
try:
    real_mt5_bridge.account_mode = lambda uid: "demo"
    try:
        w = Mt5World(2)
        r = ES.run(USER, ctid=BR.MT5_ACCOUNT_ID, stopper=w.stopper,
                   opener=w.opener, closer=w.closer)
        check("the stop ran", r["automation"]["stopped"] is True)
        check("both MT5 positions were read and closed — the real mode_fn "
              "did not refuse them as 'not a demo account'",
              w.log == ["stop", "read", "close:500", "close:501", "read"],
              w.log)
        check("verified flat", r["allFlat"] is True, r)
        check("the sentence confirms it, not 'not confirmed'",
              "Confirmed" in r["sentence"] and "stillOpen" not in str(r["sentence"]),
              r["sentence"])
    finally:
        real_mt5_bridge.account_mode = orig_account_mode

    real_mt5_bridge.account_mode = lambda uid: "live"
    try:
        w2 = Mt5World(1)
        r2 = ES.run(USER, ctid=BR.MT5_ACCOUNT_ID, stopper=w2.stopper,
                   opener=w2.opener, closer=w2.closer)
        check("a LIVE MT5 account is refused just like a live cTrader one — "
              "the stop still ran, but nothing was read or closed",
              w2.log == ["stop"] and r2["allFlat"] is False, w2.log)
    finally:
        real_mt5_bridge.account_mode = orig_account_mode
finally:
    mt5_link.broker_kind = orig_broker_kind


print("\n[3] the emergency/stop route resolves a missing ctid to MT5's own "
      "sentinel once MT5 is active, instead of a stale cTrader selection")
api_src = open(os.path.join(ROOT, "apex", "platform", "api.py"), encoding="utf-8").read()
seg = api_src[api_src.index('if route == "emergency/stop":'):]
seg = seg[:seg.index('# ── automation control')]
check("the route checks the active broker before falling back to a cTrader "
      "selection", "mt5_link" in seg and "broker_kind(p.user_id)" in seg, seg)
check("and resolves to the MT5 sentinel account id when it is MT5",
      "_read.MT5_ACCOUNT_ID" in seg, seg)
check("the cTrader-only fallback is still reached when MT5 is not active",
      "_selected_ctid_strict(p.user_id)" in seg, seg)

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print(f"  - {f}")
    sys.exit(1)
print("All emergency-stop MT5 checks passed.")
