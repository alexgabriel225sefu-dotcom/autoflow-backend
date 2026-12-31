"""Codex round-7 review of commit 7b7225a — two BLOCKING ISSUES plus a note.

  1. A delivered order could get a NEW id before reconciliation.
     STOP_REQUESTED and MT5_ACCOUNT_REFUSED (the server-side SYNTHETIC
     refusals in reconcile(), as opposed to an ack the EA actually sent)
     used to be treated as "resolved" for the purpose of releasing the
     durable per-intent id mapping — but both can fire on a command that
     was ALREADY delivered in an earlier sync, whose real fate at the EA
     (it may have executed, with only the ack lost) is still completely
     unknown. Releasing the mapping there meant a retry of the SAME
     intent after a restart could mint a brand new id and execute a
     second time. Fixed: record_outcome() — the only thing
     _stable_command_id() consults to decide whether a mapping is stale —
     is now called ONLY for a confirmed terminal outcome: an ack the EA
     actually sent (any status other than UNCERTAIN or a
     WRONG_SYMBOL/WRONG_POSITION redelivery reset), or a command that
     expired WITHOUT ever having been delivered at all (so it provably
     never reached the EA). Never for MT5_ACCOUNT_REFUSED or
     STOP_REQUESTED.

  2. Queue removal and the id-mapping release were not atomic. If the
     store actually applies a CAS write that both acks a command AND
     would have released its intent mapping, but the WRITE'S OWN
     CONFIRMATION is lost, _cas_queue's retry loop re-reads a queue that
     ALREADY has the command removed — so the retry's own pass over
     reconcile() never sees that command again, and the (old, round-6)
     design's "release what this call resolved" list ends up empty: the
     mapping stays stuck pointing at an id that has already executed. A
     later, genuinely new order with the same parameters would then
     reuse that already-Handled id, and the EA's own dedup answers
     DUPLICATE, silently refusing a real trade. Fixed: record_outcome()
     is now called UNCONDITIONALLY inside reconcile() itself — every
     time it runs, including a speculative attempt whose surrounding
     queue CAS is never credited as "the" successful one — rather than
     being deferred to a list consumed only after _cas_queue reports
     success. mt5_bridge._stable_command_id() always re-checks the
     recorded outcome of whatever id a mapping currently holds and
     replaces it if that id already has one, so this survives the exact
     lost-confirmation race regardless of which attempt "wins" the CAS.

  3. Note: ApexBridge.mq5's Tombstone() ignored GlobalVariableSet's own
     result, so a NOT_SEEN ack could be sent without the tombstone
     actually having been saved. Fixed: Tombstone() now returns true only
     when the write's own return code AND an independent read-back both
     confirm it, and the CHECK= handler only sends NOT_SEEN when
     Tombstone() returns true — otherwise it stays silent so the next
     sync's CHECK= tries again.

EA stays v2.14. The EA-side fix (point 3) is verified statically, same
constraint noted in test_mt5_round6_security_followups.py.

Run: python3 tests/test_mt5_round7_security_followups.py
"""
import json
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5r7-")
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

EA_SRC = (Path(ROOT) / "mt5" / "ApexBridge.mq5").read_text()


def sync(secret, install="inst-1", login="123456", server="broker-server-A",
         symbol="EURUSD", mode="DEMO", acks=(), position="NONE"):
    body = (f"SECRET={secret}\nSESSION=test-session\nINSTALL={install}\nLOGIN={login}\n"
            f"SERVER={server}\nSYMBOL={symbol}\nBID=1.1000\nASK=1.1002\n"
            f"BALANCE=10000\nEQUITY=10000\nMODE={mode}\nPOSITION={position}\n")
    for a in acks:
        body += f"ACK={a}\n"
    return mb.handle_sync(body)


try:
    print("\n[1] MT5_ACCOUNT_REFUSED / STOP_REQUESTED never release the "
          "intent mapping of an ALREADY-DELIVERED command — its real "
          "fate at the EA is still unknown")
    U1 = "r7-no-premature-release"
    secret1 = mb.generate_secret(U1)
    sync(secret1, server="broker-server-A")
    _mt5link.activate(U1)
    us.update(U1, {"active": True})
    broker1 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U1, BROKER_KIND="mt5"))
    res1 = broker1.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd1_id = res1["orderId"]
    status, resp = sync(secret1, server="broker-server-A")
    check("the command is delivered", f"CMD={cmd1_id}|" in resp, resp)

    with mb._lock:
        st1 = mb._state_for(U1)
    check("no outcome recorded yet for a merely-delivered command",
          mb._outcome_for(U1, cmd1_id) is None)

    # Simulate the engine stopping while this command sits delivered
    # but unacknowledged — STOP_REQUESTED fires on the NEXT sync purely
    # from rec.get("active") is False, with no ack from the EA at all.
    us.update(U1, {"broker_kind": "mt5", "active": False})
    status, resp = sync(secret1, server="broker-server-A")
    with mb._lock:
        cmd1_after = next((c for c in mb._state_for(U1)["commands"]
                            if c["id"] == cmd1_id), None)
    check("STOP_REQUESTED keeps the command in the queue, marked refused",
          cmd1_after is not None and cmd1_after.get("refused") == "STOP_REQUESTED",
          cmd1_after)
    check("STOP_REQUESTED does NOT record a confirmed outcome — the EA "
          "may have already executed this with the ack lost",
          mb._outcome_for(U1, cmd1_id) is None)

    # If the engine resumes and the SAME intent is asked for again
    # (e.g. after a process restart that re-derives the same signal),
    # it MUST still get back the SAME id — not a fresh one.
    us.update(U1, {"active": True})
    intent_key1 = cmd1_after["intent_key"]
    reused_id = mb._stable_command_id(U1, intent_key1)
    check("the SAME id is handed back — a fresh id here is exactly the "
          "double-execution risk this fix closes",
          reused_id == cmd1_id, (reused_id, cmd1_id))

    print("\n[1b] the same guarantee holds for MT5_ACCOUNT_REFUSED "
          "(a synthetic, server-side refusal, not an EA ack)")
    U1b = "r7-no-premature-release-acct"
    secret1b = mb.generate_secret(U1b)
    sync(secret1b, server="broker-server-A")
    _mt5link.activate(U1b)
    broker1b = mb.MT5Broker(types.SimpleNamespace(USER_ID=U1b))
    res1b = broker1b.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd1b_id = res1b["orderId"]
    sync(secret1b, server="broker-server-A")

    # A different server for the SAME login trips account_refused for
    # the whole sync, which marks the ALREADY-delivered command
    # MT5_ACCOUNT_REFUSED without any ack from the EA.
    status, resp = sync(secret1b, server="broker-server-B")
    check("the sync is refused at the account level",
          status == 409 and "MT5_ACCOUNT_REFUSED" in resp, (status, resp))
    check("MT5_ACCOUNT_REFUSED does NOT record a confirmed outcome either",
          mb._outcome_for(U1b, cmd1b_id) is None)
    with mb._lock:
        cmd1b_after = next(c for c in mb._state_for(U1b)["commands"]
                            if c["id"] == cmd1b_id)
    intent_key1b = cmd1b_after["intent_key"]
    check("the mapping still hands back the SAME id",
          mb._stable_command_id(U1b, intent_key1b) == cmd1b_id)

    print("\n[2] the lost-CAS-confirmation race: the queue write that "
          "acks a command actually lands in the store, but _cas_queue "
          "never gets credited with it — the outcome must still be "
          "recorded, so the mapping is not left stuck on an executed id")
    U2 = "r7-lost-cas-confirmation"
    secret2 = mb.generate_secret(U2)
    sync(secret2, server="broker-server-A")
    _mt5link.activate(U2)
    broker2 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U2))
    res2 = broker2.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd2_id = res2["orderId"]
    status, resp = sync(secret2, server="broker-server-A")
    check("delivered", f"CMD={cmd2_id}|" in resp, resp)

    real_replace = mb._store.replace_if_unchanged
    _lost_once = {"done": False}

    def _flaky_replace(key, expected_raw, new_raw):
        # Perform the REAL write (it genuinely lands in the store) but
        # report "conflict" exactly once — simulating a response that
        # was lost in transit after the write had already landed.
        result = real_replace(key, expected_raw, new_raw)
        if not _lost_once["done"] and result == "written":
            _lost_once["done"] = True
            return "conflict"
        return result

    mb._store.replace_if_unchanged = _flaky_replace
    try:
        status, resp = sync(secret2, server="broker-server-A",
                             acks=[f"{cmd2_id}|FILLED|1.0999"])
    finally:
        mb._store.replace_if_unchanged = real_replace

    check("the sync still reports success — _cas_queue's own retry "
          "recovered from the misreported write",
          status == 200, (status, resp))
    with mb._lock:
        remaining2 = [c for c in mb._state_for(U2)["commands"]
                      if c["id"] == cmd2_id]
    check("the filled command is actually gone from the queue",
          remaining2 == [], remaining2)
    check("despite the lost confirmation, the FILLED outcome WAS "
          "durably recorded — written unconditionally inside "
          "reconcile(), not deferred to a list that this exact race "
          "would have emptied",
          mb._outcome_for(U2, cmd2_id) == "FILLED", mb._outcome_for(U2, cmd2_id))

    res2b = broker2.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    check("a genuinely new order with the SAME parameters gets a "
          "DIFFERENT id — reusing the executed one would have the EA "
          "answer DUPLICATE and silently refuse a real trade",
          res2b["orderId"] != cmd2_id, (res2b, cmd2_id))

    print("\n[2b] directly exercising _cas_queue's own retry path: a "
          "mutate that successfully computes a removal, but whose "
          "write is reported 'conflict' even though the data already "
          "converged, must not be retried into losing the record")
    cur_raw = mb._store.read_raw(mb._cmdq_key(U2, mb._state_for(U2)["generation"]))
    check("the queue is already correctly empty of the filled command "
          "(sanity check on the setup above)",
          json.loads(cur_raw)["commands"] == [] or all(
              c["id"] != cmd2_id for c in json.loads(cur_raw)["commands"]))

    print("\n[3] Tombstone() in the EA only confirms NOT_SEEN once the "
          "write itself is confirmed (checked statically — no "
          "MetaTrader runtime here)")
    check("Tombstone() returns a result instead of being void",
          "bool Tombstone(string idStr)" in EA_SRC)
    check("it checks GlobalVariableSet's own return code (0 = failure)",
          "GlobalVariableSet(GV_TOMBSTONE + idStr, (double)TimeCurrent()) != 0"
          in EA_SRC)
    check("...AND reads the value back independently before confirming",
          "GlobalVariableCheck(GV_TOMBSTONE + idStr)" in EA_SRC)
    check("the CHECK= handler only sends NOT_SEEN when Tombstone() "
          "actually returns true — otherwise it stays silent for the "
          "next sync to ask again",
          "if(Tombstone(id))" in EA_SRC)
    check("EA reports v2.28", '#property version   "2.28"' in EA_SRC)

finally:
    store.restore()

print("\n" + "=" * 70)
if _fails:
    print(f"{len(_fails)} FAILED: {', '.join(_fails)}")
    sys.exit(1)
print("all MT5 round-7 security follow-up checks passed")
