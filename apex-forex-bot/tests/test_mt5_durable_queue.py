"""The P1 Codex's review flagged: the command queue lived only in one
process's memory, so a restart lost pending orders, and two instances each
kept their own copy — a sync landing on instance A and an order queued on
instance B could never meet. mt5_bridge now mirrors the queue to the shared
store (user_store.get_blob/set_blob) on every sync and every place_order,
when one is configured. This proves that mirroring actually works, with a
real (mocked) shared backend behind both get_blob and set_blob — not just
get_blob_strict/set_blob/del_blob the way the other MT5 test files mock it,
since those leave get_blob/set_blob pointed at the real, unreachable-in-dev
implementation and so never exercise this path at all.

Run: python3 tests/test_mt5_durable_queue.py
"""
import json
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


class SharedBackend:
    """A real-enough stand-in for Redis/Upstash: one dict, shared by every
    reference to user_store in this process — exactly what makes the
    durable-queue code path reachable, unlike the other MT5 test files'
    MemStore, which leaves get_blob/set_blob pointed at the real
    (unreachable-in-dev) implementation."""

    def __init__(self):
        self.kv = {}
        self.users = {}

    def install(self):
        self.saved = {n: getattr(user_store, n) for n in (
            "load", "update", "get_blob", "get_blob_strict", "set_blob",
            "set_blob_nx", "del_blob", "_eval", "_USE_REDIS",
            "claim_value", "release_claim")}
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
        user_store.get_blob = lambda k: self.kv.get(k)
        user_store.get_blob_strict = lambda k: self.kv.get(k)
        user_store.set_blob = lambda k, v, ttl_s=None: self.kv.__setitem__(k, v) or True
        user_store.set_blob_nx = lambda k, v: (False if k in self.kv else (self.kv.__setitem__(k, v) or True))
        user_store.del_blob = lambda k: (1 if self.kv.pop(k, None) is not None else 0)

        # apex.platform.store.replace_if_unchanged's compare-and-set goes
        # through user_store._eval (a real Lua script in production) — a
        # faithful fake so the atomic path, not just a plain get/set, is
        # what this file's "two instances" scenarios actually exercise.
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


backend = SharedBackend()
backend.install()

from apex.brokers import mt5_bridge as mb  # noqa: E402
from mt5_clock import confirmed
confirmed(mb)
from apex.platform import store as _store  # noqa: E402

try:
    print("\n1. a command placed on one instance reaches the EA via another")
    tok = mb.generate_secret("durable-user")
    broker_a = mb.MT5Broker(types.SimpleNamespace(USER_ID="durable-user"))
    sync = (f"SECRET={tok}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.08\nASK=1.0801\n"
            f"BALANCE=1000\nEQUITY=1000\nMODE=DEMO\nPOSITION=NONE\n")
    mb.handle_sync(sync)
    broker_a.place_order("BUY", 100_000, "EURUSD")

    # Simulate a second process: its own empty in-process cache, the same
    # shared backend.
    with mb._lock:
        mb._by_user.pop("durable-user", None)
    status, resp = mb.handle_sync(sync)
    check("the OTHER instance's sync still returns the queued command",
          "CMD=" in resp and "|OPEN|BUY|" in resp, resp)

    print("\n2. a restart (in-process state wiped) does not lose a pending order")
    with mb._lock:
        mb._by_user.pop("durable-user", None)
    status, resp = mb.handle_sync(sync)
    check("the command survives a simulated restart",
          "CMD=" in resp and "|OPEN|BUY|" in resp, resp)

    print("\n3. once the EA acks it, it is gone from the durable queue too, "
          "not just the in-process copy")
    cmd_id = resp.split("CMD=")[1].split("|")[0]
    ack_body = sync + f"ACK={cmd_id}|FILLED|1.08005\n"
    status, resp = mb.handle_sync(ack_body)
    check("acked", "OK" in resp)
    with mb._lock:
        mb._by_user.pop("durable-user", None)  # another simulated restart
    status, resp = mb.handle_sync(sync)
    check("the acked command does not come back from a fresh instance",
          "CMD=" not in resp, resp)

    print("\n4. two orders placed on two different (simulated) instances "
          "both survive — neither overwrites the other")
    with mb._lock:
        mb._by_user.pop("durable-user", None)
    broker_b = mb.MT5Broker(types.SimpleNamespace(USER_ID="durable-user"))
    mb.handle_sync(sync)
    broker_a.place_order("BUY", 100_000, "EURUSD")
    with mb._lock:
        mb._by_user.pop("durable-user", None)  # "b" never saw "a"'s append in memory
    mb.handle_sync(sync)
    broker_b.place_order("SELL", 50_000, "EURUSD")
    status, resp = mb.handle_sync(sync)
    check("both commands are present, not one clobbering the other",
          resp.count("CMD=") == 2, resp)

    print("\n4b. a genuine concurrent write is retried, not clobbered — the P1 "
          "a plain get-then-set around the queue could not have closed")
    with mb._lock:
        mb._by_user.pop("durable-user", None)
    key = mb._cmdq_key("durable-user")
    calls = {"n": 0}
    real_replace = _store.replace_if_unchanged

    def flaky_replace(k, expected, new):
        # On the FIRST attempt only, simulate another instance's write
        # landing between this call's read and its write — exactly the
        # interleaving Codex's harness found. The real implementation
        # must see its `expected` no longer matches and retry against the
        # now-current value instead of overwriting it.
        calls["n"] += 1
        if calls["n"] == 1:
            state = json.loads(backend.kv[k])
            state["commands"].append({"id": 999999, "line": "999999|CLOSE"})
            backend.kv[k] = json.dumps(state)
        return real_replace(k, expected, new)

    _store.replace_if_unchanged = flaky_replace
    try:
        new_list, ok = mb._cas_queue(
            "durable-user", lambda cur: cur + [{"id": 1, "line": "1|CLOSE"}])
    finally:
        _store.replace_if_unchanged = real_replace
    check("the retry succeeded", ok is True, (new_list, ok))
    check("the interleaved writer's entry (999999) survived the retry — "
          "not clobbered by a blind overwrite",
          any(c["id"] == 999999 for c in new_list), new_list)
    check("this call's own entry (1) is also present",
          any(c["id"] == 1 for c in new_list), new_list)
    check("more than one attempt was actually needed — this proved the "
          "retry path, not just the happy path", calls["n"] >= 2, calls["n"])

    print("\n5. disconnect refuses unresolved commands")
    try:
        mb.revoke("durable-user")
    except mb.PendingCommands:
        pass
    else:
        raise AssertionError("disconnect discarded unresolved commands")
    pending, _ = mb._load_durable_queue("durable-user")
    ack_all = "".join(f"ACK={c['id']}|FILLED|1.08\n"
                      for c in pending if c.get("delivered"))
    mb.handle_sync(sync + ack_all)
    mb.revoke("durable-user")
    raw = user_store.get_blob(mb._cmdq_key("durable-user"))
    check("the shared queue blob is emptied on revoke",
          raw in (None, "[]"), raw)

    print("\n6. reconnecting (a fresh secret) starts from an empty queue")
    tok2 = mb.generate_secret("durable-user")
    raw = user_store.get_blob(mb._cmdq_key("durable-user"))
    check("a fresh secret does not inherit a stale queue",
          raw in (None, "[]"), raw)

    print("\n7. place_order() refuses to say QUEUED when a configured "
          "backend cannot confirm the write — the other half of the P1: "
          "a silent gap between 'in memory has it' and 'durable has it' "
          "is exactly how an accepted order used to vanish on the next sync")
    with mb._lock:
        mb._by_user.pop("durable-user", None)
    broker_c = mb.MT5Broker(types.SimpleNamespace(USER_ID="durable-user"))
    sync_c = (f"SECRET={tok2}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.08\nASK=1.0801\n"
              f"BALANCE=1000\nEQUITY=1000\nMODE=DEMO\nPOSITION=NONE\n")
    mb.handle_sync(sync_c)

    def always_unavailable(k, expected, new):
        return "unavailable"

    _store.replace_if_unchanged = always_unavailable
    try:
        try:
            # Deliberately distinct sl/tp from every earlier BUY/EURUSD
            # call in this file: this must be a genuinely FRESH intent, so
            # _stable_command_id() takes its "no mapping yet" path
            # (set_blob_nx, unaffected by this test's replace_if_unchanged
            # override) and succeeds — isolating the failure this section
            # tests to the DURABLE QUEUE's own CAS, not id-assignment
            # (which test_mt5_round8_security_followups.py covers).
            broker_c.place_order("BUY", 100_000, "EURUSD", sl=1.05, tp=1.15)
            check("place_order raises instead of claiming QUEUED", False)
        except RuntimeError as e:
            check("place_order raises instead of claiming QUEUED",
                  "could not confirm" in str(e), str(e))
    finally:
        _store.replace_if_unchanged = real_replace
    raw = user_store.get_blob(mb._cmdq_key("durable-user"))
    check("the unconfirmed order never made it into the durable queue either",
          mb._load_durable_queue("durable-user")[0] == [], raw)

finally:
    backend.restore()

print(f"\n{'ALL PASSED' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
