"""The P0 from Codex's review of 0a24d59: a dual-linked user could pass
cTrader-demo checks in gates.authorize_order while the order was actually
being dispatched to the MT5 terminal, because:

  * gates._platform_mode asked ctrader_link ONLY — an MT5-only or MT5-active
    account was never "a platform account" to it, so none of the live
    reclassification or platform live gates in authorize_order ever ran for
    MT5, whatever the EA-reported account mode actually was.
  * user_loop._make_broker's fake_cfg carries CTRADER_ACCOUNT_ID/CTRADER_ENV
    unconditionally (the rule engine reads one broker-agnostic cfg object),
    and both authorize_order call sites passed those straight through as
    bound_account/bound_env/bound_paper even when the broker actually bound
    was MT5Broker.

This proves both are now closed: _platform_mode classifies an MT5 account by
its own EA-verified mode, and user_loop._gate_binding describes the broker a
loop is actually bound to rather than its unrelated cTrader fields.

Run: python3 tests/test_mt5_live_binding_gap.py
"""
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5livegap-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
os.environ["PAPER_TRADING"] = "false"
for v in ("A4T_LIVE_EXECUTION", "APEX_ALLOW_LIVE_ACCOUNTS",
          "A4T_LIVE_PILOT_PAIRS", "A4T_LIVE_PILOT_SYMBOLS",
          "A4T_LIVE_PILOT_MAX_UNITS"):
    os.environ.pop(v, None)

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(name if not detail else f"{name} — {detail}")
        print(f"  FAIL {name} {detail}")


class MemStore:
    def __init__(self):
        self.kv = {}
        self.users = {}

    def install(self):
        import apex.user_store as us
        self.saved = {n: getattr(us, n) for n in (
            "load", "read_fields_strict", "update", "get_blob_strict", "set_blob", "del_blob",
            "_eval", "_USE_REDIS", "claim_value", "release_claim")}
        us._USE_REDIS = True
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
        us.claim_value = claim
        us.release_claim = release
        us.load = lambda uid: dict(self.users.get(str(uid), {}))
        us.read_fields_strict = lambda uid, *names: {
            n: self.users.get(str(uid), {}).get(n) for n in names}
        us.update = (lambda uid, patch, **k:
                    self.users.setdefault(str(uid), {}).update(patch) or True)
        us.get_blob_strict = lambda k: self.kv.get(k)
        us.set_blob = lambda k, v, ttl_s=None: self.kv.__setitem__(k, v) or True
        us.del_blob = lambda k: (1 if self.kv.pop(k, None) is not None else 0)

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
        us._eval = _fake_eval

    def restore(self):
        import apex.user_store as us
        for n, f in self.saved.items():
            setattr(us, n, f)


store = MemStore()
store.install()

from apex import gates                                  # noqa: E402
from known_account import FLAT  # noqa: E402
from apex import user_store as us                        # noqa: E402
from apex import user_loop                                # noqa: E402
from apex.platform import mt5_link as _mt5link            # noqa: E402
from apex.brokers import mt5_bridge as mb                  # noqa: E402

USER = "mt5-p0-user"

try:
    secret = _mt5link.connect(USER)["secret"]

    def sync(mode):
        body = (f"SECRET={secret}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.10000\nASK=1.10020\n"
                f"BALANCE=5000.00\nEQUITY=5000.00\nMODE={mode}\n")
        status, resp = mb.handle_sync(body)
        assert status in (200, 409) and "CMD=" not in resp, (status, resp)

    print("\n[1] _platform_mode sees nothing for an MT5 account before this fix "
          "would have, and now classifies it by the EA's own report")
    sync("DEMO")
    _mt5link.activate(USER)
    check("gates._platform_mode now reports the EA-verified mode, not None",
          gates._platform_mode(USER) == "demo", gates._platform_mode(USER))

    print("\n[2] a demo MT5 account behaves like a demo cTrader account — "
          "unaffected by this fix, still allowed")
    us.update(USER, {"license_key": "test-licence"})
    d, rid = gates.authorize_order(
        USER, symbol="EURUSD", side="BUY", units=1000, origin="signal",
        dash=FLAT, bound_account=None, bound_env="demo", bound_paper=False)
    check("a verified-demo MT5 order is authorized", bool(d), d.as_dict())

    print("\n[3] THE P0 ITSELF: the EA now reports a LIVE account. Before this "
          "fix, _platform_mode still returned None for MT5 (ctrader_link only "
          "knows about cTrader), so `is_platform` was False, `live` stayed "
          "False from the stored paper flag, and the order sailed through "
          "with NONE of the live gates — entitlement-unknown allowed, the "
          "broker-environment check skipped (is_platform-gated), and step 5b's "
          "§1/§2/§3/§9 platform live gates never asked at all.")
    sync("LIVE")
    check("gates._platform_mode now reports 'live' for the same account",
          gates._platform_mode(USER) == "live", gates._platform_mode(USER))
    d2, rid2 = gates.authorize_order(
        USER, symbol="EURUSD", side="BUY", units=1000, origin="signal",
        # Even passing the OLD, wrong, cTrader-shaped binding (as if the
        # caller still hadn't been fixed) must not let this through: the
        # classification alone must deny it.
        bound_account="", bound_env="demo", bound_paper=False)
    check("a live MT5 account is DENIED, not silently authorized",
          not bool(d2), d2.as_dict())
    check("denied for a live-money reason, not something incidental",
          d2.reason in ("PLATFORM_DISCONNECTED", "ACCOUNT_CHANGED",
                        "LIVE_GUARD_FAILED", "ENTITLEMENT_UNKNOWN",
                        "NOT_ENTITLED", "ACCOUNT_MODE_UNVERIFIED"),
          d2.reason)

    print("\n[4] an EA that has never reported a mode (None) is 'unknown', "
          "which also denies — a fact we could not establish is not a fact "
          "in our favour")
    mb._by_user[USER]["mode"] = None
    check("gates._platform_mode maps an unreported mode to 'unknown', "
          "never defaulting to demo",
          gates._platform_mode(USER) == "unknown", gates._platform_mode(USER))

    print("\n[5] user_loop._gate_binding describes the ACTUAL bound broker, "
          "not whatever cTrader fields happen to be sitting on the shared cfg")
    fake_cfg_mt5 = types.SimpleNamespace(
        BROKER_KIND="mt5", MT5_VERIFIED_MODE="live",
        CTRADER_ACCOUNT_ID="", CTRADER_ENV="demo", PAPER_TRADING=False)
    binding = user_loop._gate_binding(fake_cfg_mt5)
    check("bound_account is None for MT5 — no cTrader ctid exists to bind to",
          binding["bound_account"] is None, binding)
    check("bound_env reflects the EA-verified MT5 mode, not the stale "
          "CTRADER_ENV='demo' default",
          binding["bound_env"] == "live", binding)
    check("bound_paper is False — MT5 has no local paper-simulation mode",
          binding["bound_paper"] is False, binding)

    fake_cfg_ct = types.SimpleNamespace(
        BROKER_KIND="ctrader", CTRADER_ACCOUNT_ID="123", CTRADER_ENV="live",
        PAPER_TRADING=False)
    binding_ct = user_loop._gate_binding(fake_cfg_ct)
    check("a cTrader-bound cfg is completely unaffected by this fix",
          binding_ct == {"bound_account": "123", "bound_env": "live",
                        "bound_paper": False}, binding_ct)

    fake_cfg_legacy = types.SimpleNamespace()
    binding_legacy = user_loop._gate_binding(fake_cfg_legacy)
    check("a cfg with no BROKER_KIND at all (every pre-existing object) "
          "still falls back to the cTrader reading, defaulting to None/.../None",
          binding_legacy == {"bound_account": None, "bound_env": None,
                             "bound_paper": None}, binding_legacy)

finally:
    store.restore()

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 live-binding P0 checks passed.")
