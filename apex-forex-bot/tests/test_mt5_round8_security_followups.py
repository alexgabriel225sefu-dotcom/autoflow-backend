"""Codex round-8 review of commit 9fa44b0 — three BLOCKING ISSUES, found
after a holistic redesign documented in docs/mt5-command-id-lifecycle.md.
Read that document first; this file tests exactly the invariants and
failure modes it describes.

  1. record_outcome() used to call _store.write_raw(), which on the
     Redis path cannot report a dropped write. If the outcome write
     silently failed but the queue's own CAS still removed the command,
     nothing was left to say the id had been used — a later identical
     trade could reuse an executed id, and the EA's dedup answers
     DUPLICATE. Fixed: record_outcome() now checks user_store.set_blob()'s
     own result and raises user_store.StoreUnavailable if it cannot be
     confirmed; reconcile() lets that propagate out of the WHOLE
     _cas_queue() attempt, so the queue mutation that would have dropped
     the command never commits either (ordering rule in the design doc).

  2. _stable_command_id() could fall through its CAS/NX-retry branches
     and return a locally-generated candidate that was never actually
     written anywhere — a "ghost" id nobody else could ever see. Fixed:
     it is now a bounded retry loop that may only return a value it
     either read as a live mapping, or wrote and got back a result code
     confirming IT was the one that committed.

  3. STOP_REQUESTED/MT5_ACCOUNT_REFUSED used to keep a command's mapping
     and queue entry around even when delivered == False — but an
     undelivered command is excluded from the EXPIRED check once marked
     refused, and never gets a CHECK= (that requires delivered=True), so
     it would sit there forever: a retry gets the same id back, finds it
     "already queued", and reports QUEUED for an order that can never be
     delivered. Fixed: an undelivered command going MT5_ACCOUNT_REFUSED
     or STOP_REQUESTED now reaches a confirmed terminal outcome and is
     dropped from the queue, exactly like EXPIRED.

Run: python3 tests/test_mt5_round8_security_followups.py
"""
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5r8-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
os.environ["PAPER_TRADING"] = "false"

from apex import config as cfg  # noqa: E402
cfg.PAPER_TRADING = False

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
        self.transition_claims = {}

    def install(self):
        import apex.user_store as us
        self.saved = {n: getattr(us, n) for n in (
            "load", "update", "get_blob_strict", "get_blob", "set_blob",
            "set_blob_nx", "del_blob", "_eval", "_USE_REDIS",
            "claim_value", "release_claim")}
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

        us.claim_value = claim
        us.release_claim = release
        us.load = lambda uid: dict(self.users.get(str(uid), {}))
        us.update = (lambda uid, patch, **k:
                     self.users.setdefault(str(uid), {}).update(patch) or True)
        us.get_blob_strict = lambda k: self.kv.get(k)
        us.get_blob = lambda k: self.kv.get(k)
        us.set_blob = lambda k, v, ttl_s=None: self.kv.__setitem__(k, v) or True
        us.del_blob = lambda k: (1 if self.kv.pop(k, None) is not None else 0)

        def _set_blob_nx(k, v):
            if k in self.kv:
                return False
            self.kv[k] = v
            return True
        us.set_blob_nx = _set_blob_nx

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

from apex import user_store as us                       # noqa: E402
from apex.platform import mt5_link as _mt5link           # noqa: E402
from apex.brokers import mt5_bridge as mb                # noqa: E402
from mt5_clock import confirmed
confirmed(mb)


def sync(secret, install="inst-1", login="123456", server="broker-server-A",
         symbol="EURUSD", mode="DEMO", acks=(), position="NONE"):
    body = (f"SECRET={secret}\nSESSION=test-session\nINSTALL={install}\nLOGIN={login}\n"
            f"SERVER={server}\nSYMBOL={symbol}\nBID=1.1000\nASK=1.1002\n"
            f"BALANCE=10000\nEQUITY=10000\nMODE={mode}\nPOSITION={position}\n")
    for a in acks:
        body += f"ACK={a}\n"
    return mb.handle_sync(body)


try:
    print("\n[1] record_outcome() fails closed when the durable write "
          "cannot be confirmed")
    U1 = "r8-outcome-write-fails"
    mb._register_scope(U1, "test-generation", {"id": 999999, "login": "1", "server": "test"})
    real_set_blob = us.set_blob
    us.set_blob = lambda k, v, ttl_s=None: False  # simulate a dropped write
    try:
        try:
            mb.record_outcome(U1, 999999, "FILLED")
            check("record_outcome() raises on an unconfirmed write", False)
        except us.StoreUnavailable:
            check("record_outcome() raises on an unconfirmed write", True)
    finally:
        us.set_blob = real_set_blob
    check("no outcome was actually recorded for that id",
          mb._outcome_for(U1, 999999) is None)

    print("\n[1b] when the outcome write fails during a real sync, the "
          "WHOLE sync fails closed — the command is NOT dropped from the "
          "queue, so the EA's ack gets reprocessed on a later retry")
    secret1 = mb.generate_secret(U1)
    sync(secret1, server="broker-server-A")
    _mt5link.activate(U1)
    broker1 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U1))
    res1 = broker1.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd1_id = res1["orderId"]
    status, resp = sync(secret1, server="broker-server-A")
    check("delivered", f"CMD={cmd1_id}|" in resp, resp)

    us.set_blob = lambda k, v, ttl_s=None: False
    try:
        status, resp = sync(secret1, server="broker-server-A",
                             acks=[f"{cmd1_id}|FILLED|1.0999"])
    finally:
        us.set_blob = real_set_blob
    check("the sync reports failure rather than silently succeeding",
          status == 503, (status, resp))
    with mb._lock:
        remaining1 = [c for c in mb._state_for(U1)["commands"]
                      if c["id"] == cmd1_id]
    check("the command is STILL in the queue — the ack was not "
          "silently consumed without a durable record of its outcome",
          len(remaining1) == 1, remaining1)
    check("no outcome was recorded for it either",
          mb._outcome_for(U1, cmd1_id) is None)

    # Now let the write actually succeed — the EA's retry (same ack)
    # must still resolve it correctly.
    status, resp = sync(secret1, server="broker-server-A",
                         acks=[f"{cmd1_id}|FILLED|1.0999"])
    check("the retried sync succeeds once the backend is healthy again",
          status == 200, (status, resp))
    with mb._lock:
        remaining1b = [c for c in mb._state_for(U1)["commands"]
                       if c["id"] == cmd1_id]
    check("now the command is gone", remaining1b == [], remaining1b)
    check("and its outcome is durably recorded",
          mb._outcome_for(U1, cmd1_id) == "FILLED")

    print("\n[2] _stable_command_id() never returns an id it has not "
          "confirmed is durably stored — a spurious CAS 'conflict' on a "
          "stale mapping must be retried, not trusted as ground truth")
    U2 = "r8-no-ghost-id"
    secret2 = mb.generate_secret(U2)
    sync(secret2, server="broker-server-A")
    _mt5link.activate(U2)
    broker2 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U2))
    res2a = broker2.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd2a_id = res2a["orderId"]
    # Resolve it so the mapping becomes STALE (has a recorded outcome) —
    # the next call for the SAME intent must replace it, which is the
    # code path this test exercises.
    mb.record_outcome(U2, cmd2a_id, "FILLED")

    real_replace = mb._store.replace_if_unchanged
    calls = {"n": 0}

    def _flaky_conflict(key, expected, new):
        calls["n"] += 1
        if calls["n"] == 1:
            # Report a conflict WITHOUT actually changing anything —
            # the spurious case: nothing else touched this key, yet the
            # first attempt is told it lost the race.
            return "conflict"
        return real_replace(key, expected, new)

    mb._store.replace_if_unchanged = _flaky_conflict
    try:
        res2b = broker2.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    finally:
        mb._store.replace_if_unchanged = real_replace

    check("more than one attempt was needed — this exercised the retry, "
          "not just the happy path", calls["n"] > 1, calls["n"])
    check("a fresh id was minted, not the already-filled one",
          res2b["orderId"] != cmd2a_id, (res2b, cmd2a_id))
    stored_mapping = mb._store.read_raw(
        mb._intent_store_key(U2, mb._open_intent_key(
            U2, "BUY", 100_000, "EURUSD", 1.09, 1.11)))
    check("the id place_order() actually returned IS the one durably "
          "stored for this intent — never a candidate that was computed "
          "but not confirmed written",
          stored_mapping == str(res2b["orderId"]),
          (stored_mapping, res2b["orderId"]))
    with mb._lock:
        cmds2 = mb._state_for(U2)["commands"]
    check("exactly one NEW command is actually queued under that "
          "confirmed id", any(c["id"] == res2b["orderId"] for c in cmds2),
          cmds2)

    print("\n[3] an UNDELIVERED command refused for the account/engine "
          "(never reached the EA) reaches a terminal outcome and is "
          "dropped — it must not block a later identical order forever")
    U3 = "r8-undelivered-refusal-terminal"
    secret3 = mb.generate_secret(U3)
    sync(secret3, server="broker-server-A")
    _mt5link.activate(U3)
    broker3 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U3))
    res3 = broker3.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd3_id = res3["orderId"]
    with mb._lock:
        cmd3_before = next(c for c in mb._state_for(U3)["commands"]
                            if c["id"] == cmd3_id)
    check("the command was never delivered yet",
          cmd3_before.get("delivered") is not True, cmd3_before)

    # A different server for the same login trips account-level refusal
    # on the VERY FIRST sync this install ever does — the command is
    # refused before it was ever given a chance to be delivered.
    status, resp = sync(secret3, server="broker-server-B")
    check("the sync is refused at the account level",
          status == 409 and "MT5_ACCOUNT_REFUSED" in resp, (status, resp))
    with mb._lock:
        remaining3 = [c for c in mb._state_for(U3)["commands"]
                      if c["id"] == cmd3_id]
    check("the never-delivered, refused command is GONE from the queue "
          "— kept, it would block forever: excluded from EXPIRED once "
          "refused, and never eligible for CHECK= (delivered=False)",
          remaining3 == [], remaining3)
    check("its outcome IS recorded — provably safe, since it never "
          "reached the EA and so cannot have executed",
          mb._outcome_for(U3, cmd3_id) == "MT5_ACCOUNT_REFUSED",
          mb._outcome_for(U3, cmd3_id))

    print("\n[3b] a LATER, genuinely new identical order is not silently "
          "swallowed as 'already queued' — it gets a fresh id and "
          "actually reaches the queue")
    sync(secret3, server="broker-server-A")  # back to a healthy account
    res3b = broker3.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    check("a fresh id, not the dead one", res3b["orderId"] != cmd3_id,
          (res3b, cmd3_id))
    with mb._lock:
        cmds3b = mb._state_for(U3)["commands"]
    check("it is actually in the queue — not silently dropped",
          any(c["id"] == res3b["orderId"] for c in cmds3b), cmds3b)

    print("\n[3c] the same guarantee holds for an undelivered "
          "STOP_REQUESTED")
    U3c = "r8-undelivered-stop-terminal"
    secret3c = mb.generate_secret(U3c)
    sync(secret3c, server="broker-server-A")
    _mt5link.activate(U3c)
    us.update(U3c, {"active": True})
    broker3c = mb.MT5Broker(types.SimpleNamespace(USER_ID=U3c, BROKER_KIND="mt5"))
    res3c = broker3c.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd3c_id = res3c["orderId"]
    us.update(U3c, {"active": False})
    status, resp = sync(secret3c, server="broker-server-A")
    check("the sync still succeeds (STOP_REQUESTED is not an account "
          "refusal)", status == 200, (status, resp))
    with mb._lock:
        remaining3c = [c for c in mb._state_for(U3c)["commands"]
                       if c["id"] == cmd3c_id]
    check("the never-delivered, STOP_REQUESTED command is gone",
          remaining3c == [], remaining3c)
    check("its outcome is recorded as STOP_REQUESTED",
          mb._outcome_for(U3c, cmd3c_id) == "STOP_REQUESTED")

finally:
    store.restore()

print("\n" + "=" * 70)
if _fails:
    print(f"{len(_fails)} FAILED: {', '.join(_fails)}")
    sys.exit(1)
print("all MT5 round-8 security follow-up checks passed")
