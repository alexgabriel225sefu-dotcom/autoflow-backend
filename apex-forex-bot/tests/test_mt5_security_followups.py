"""Codex's follow-up review of PR #6 at commit a38a1e3 — the two findings
fixed here:

  * P1: activate() accepted a verified LIVE or CONTEST account and flipped
    broker_kind to "mt5" anyway, with the only lockout living in the web UI
    (client-side, so a direct authenticated POST bypassed it). Later order
    gates refuse live orders today, but activation itself contradicted the
    "live trading is closed" product invariant and left a future bypass if
    an order gate were ever loosened without this one noticed.
  * P1: mt5/connect (secret regeneration) was callable while automation was
    RUNNING. generate_secret() unconditionally resets the durable command
    queue to "[]" — correct for a genuinely new connection, but it silently
    drops any order still queued for a loop that is still live.

The P2 from the same review ("CONTEST shows activatable but automation
refuses it") is closed as a side effect of the first fix: canActivate is
now true only for a verified DEMO account, so CONTEST never shows as
activatable in the first place.

Run: python3 tests/test_mt5_security_followups.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5secfu-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
os.environ["PAPER_TRADING"] = "false"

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
            "load", "update", "get_blob_strict", "get_blob", "set_blob",
            "del_blob", "_eval", "_USE_REDIS", "claim_value", "release_claim")}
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
        us.update = (lambda uid, patch, **k:
                    self.users.setdefault(str(uid), {}).update(patch) or True)
        # apex.platform.store._read's non-strict path calls get_blob, not
        # get_blob_strict — automation._read/_write (used below to flip a
        # user's loop to RUNNING) go through that non-strict path.
        us.get_blob_strict = lambda k: self.kv.get(k)
        us.get_blob = lambda k: self.kv.get(k)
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

from apex import user_store as us                        # noqa: E402
from apex import user_loop as _ul                         # noqa: E402
from apex.platform import mt5_link as _mt5link            # noqa: E402
from apex.platform import automation as _auto             # noqa: E402
from apex.brokers import mt5_bridge as mb                  # noqa: E402

USER_LIVE = "mt5-secfu-live"
USER_CONTEST = "mt5-secfu-contest"
USER_RUNNING = "mt5-secfu-running"


def sync(user_id, mode):
    secret = us.load(user_id)["mt5_bridge_secret"]
    body = (f"SECRET={secret}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.10000\nASK=1.10020\n"
            f"BALANCE=5000.00\nEQUITY=5000.00\nMODE={mode}\n")
    status, resp = mb.handle_sync(body)
    assert status == 200 and resp.startswith("OK"), (status, resp)


try:
    print("\n[1] activate() refuses a verified LIVE account server-side, "
          "not just in the UI")
    _mt5link.connect(USER_LIVE)
    sync(USER_LIVE, "LIVE")
    try:
        _mt5link.activate(USER_LIVE)
        check("activate() raised for a live account", False,
              "it returned instead of raising")
    except _mt5link.ActivationRefused as e:
        check("activate() refuses with LIVE_CLOSED", e.code == "LIVE_CLOSED",
              e.code)
    check("broker_kind was NOT flipped to mt5",
          _mt5link.broker_kind(USER_LIVE) == "ctrader",
          _mt5link.broker_kind(USER_LIVE))

    print("\n[2] activate() refuses a verified CONTEST account the same way "
          "(closes the P2: CONTEST must never show activatable either)")
    _mt5link.connect(USER_CONTEST)
    sync(USER_CONTEST, "CONTEST")
    try:
        _mt5link.activate(USER_CONTEST)
        check("activate() raised for a contest account", False,
              "it returned instead of raising")
    except _mt5link.ActivationRefused as e:
        check("activate() refuses CONTEST with LIVE_CLOSED",
              e.code == "LIVE_CLOSED", e.code)
    status = _mt5link.public_status(USER_CONTEST)
    check("public_status.canActivate is False for a verified CONTEST account",
          status["canActivate"] is False, status)

    print("\n[3] a verified DEMO account is unaffected — still activatable")
    secret_demo_user = "mt5-secfu-demo"
    _mt5link.connect(secret_demo_user)
    sync(secret_demo_user, "DEMO")
    result = _mt5link.activate(secret_demo_user)
    check("activate() still accepts demo", result == {
        "activated": True, "mode": "demo"}, result)

    print("\n[4] mt5/connect refuses to regenerate the secret while "
          "automation is RUNNING, so a queued order cannot be silently "
          "dropped by the queue reset inside generate_secret()")
    first_secret = _mt5link.connect(USER_RUNNING)["secret"]
    sync(USER_RUNNING, "DEMO")
    _mt5link.activate(USER_RUNNING)
    _auto._write(USER_RUNNING, {
        "state": _auto.RUNNING, "ruleDocId": "r1", "mode": "demo"})
    # The gate now asks whether the loop is genuinely alive, not just
    # whether the record says RUNNING — see mt5_link._automation_blocks_mt5_change.
    _ul._loops[str(USER_RUNNING)] = {"running": True}
    try:
        _mt5link.connect(USER_RUNNING)
        check("connect() raised while automation RUNNING", False,
              "it returned instead of raising")
    except _mt5link.ConnectRefused as e:
        check("connect() refuses with AUTOMATION_RUNNING",
              e.code == "AUTOMATION_RUNNING", e.code)
    check("the secret was NOT replaced",
          us.load(USER_RUNNING)["mt5_bridge_secret"] == first_secret)

    print("\n[5] once automation is stopped, regenerating works again")
    _auto._write(USER_RUNNING, {
        "state": _auto.STOPPED, "ruleDocId": "r1", "mode": "demo"})
    _ul._loops.pop(str(USER_RUNNING), None)
    new_secret = _mt5link.connect(USER_RUNNING)["secret"]
    check("connect() succeeds once automation is stopped",
          new_secret != first_secret)

except AssertionError as e:
    check("unexpected assertion", False, str(e))
finally:
    store.restore()

print("\n" + "=" * 62)
if _fails:
    print(f"{len(_fails)} FAILED: {', '.join(_fails)}")
    sys.exit(1)
print("all mt5 security follow-up checks passed")
