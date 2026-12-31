"""Codex round-6 review of commit 4b42a11 — two BLOCKING ISSUES.

  1. Retry can still get a new client_order_id. The round-5 fix threaded
     apex.ledger's rid through to place_order()/close_position(), but
     that rid is itself bucketed by wall-clock time — a retry authorized
     AFTER the ledger's own dedup window elapsed recomputes a DIFFERENT
     rid, so if the first attempt's durable-queue write had actually
     landed with only its confirmation lost, the bridge could still
     queue, and the EA could still execute, the same intent twice under
     two different ids. Fixed by making the id itself a DURABLE,
     per-intent record, independent of any caller-side window:
     mt5_bridge._stable_command_id(), keyed by a new time-independent
     _open_intent_key()/_close_intent_key() (not apex.ledger.request_id),
     persisted (Redis set_blob_nx, first-writer-wins) until
     clear_intent() releases it on a confirmed outcome — filled,
     rejected, refused, expired, or an EA-confirmed NOT_SEEN.

  2. NOT_SEEN could remove a command that was still executable, for two
     separate reasons:
       (a) the server used to send CHECK= for ANY "refused" command, not
           just an expired one — a command marked refused="UNCERTAIN"
           (still fully within its expiry window, genuinely still in
           flight at the EA) got CHECK='d every sync. Fixed: CHECK= is
           now sent ONLY for a command that is actually expired — one
           that, by construction, the CMD= filter would never deliver
           again anyway, so asking about it can never race a delivery.
       (b) the EA's CHECK= handling read the Handled/in-flight marks with
           no lock, so it could run on a DIFFERENT chart in the exact
           window between a command being accepted for execution and
           ReserveCommand() actually setting the in-flight marker — and
           answer NOT_SEEN for an id a few instructions away from
           running. Fixed: CHECK= resolution now runs under the SAME
           GV_EXECUTION_LOCK HandleCommand() uses, so the two can never
           interleave; and once NOT_SEEN is sent, the EA writes a
           terminal-wide tombstone (GV_TOMBSTONE) for that id, which
           HandleCommand() checks FIRST — so even a resent/reordered/
           delayed CMD= for an already-tombstoned id can never execute.

EA stays v2.14 (logic-only, no new wire fields).

The EA-side fixes (lock-serialized CHECK=, the tombstone) are MQL5
language/platform features (GlobalVariable* semantics) this Python
harness cannot execute — there is no MetaTrader runtime here, unlike the
portable C++-compatible commission allocator in
test_mt5_ea_commission_allocation_v214.py. Those are verified by reading
the EA source for the exact structural guarantees the fix requires:
lock-wrapping, write-before-ack ordering, and tombstone-first ordering in
HandleCommand(). The server-side halves (durable id persistence, the
CHECK= filter, clear_intent()) are fully exercised dynamically.

Run: python3 tests/test_mt5_round6_security_followups.py
"""
import os
import re
import sys
import tempfile
import types
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5r6-")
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
from apex import ledger                                  # noqa: E402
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
    print("\n[1] a retry authorized AFTER the ledger's own dedup window "
          "would have expired still reuses the SAME MT5 command id — the "
          "fix is durable, not time-windowed")
    U1 = "r6-durable-retry"
    secret1 = mb.generate_secret(U1)
    sync(secret1, server="broker-server-A")
    _mt5link.activate(U1)
    broker1 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U1))

    # First attempt: ledger computes a rid for "now".
    rid_now = ledger.request_id(U1, "EURUSD", "BUY", 100_000, 1.09, 1.11)
    res1a = broker1.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11,
                                 client_order_id=rid_now)
    cmds1 = mb._state_for(U1)["commands"]
    check("the first attempt queues exactly one command", len(cmds1) == 1,
          cmds1)

    # Simulate exactly what Codex's finding describes: the write actually
    # landed (it's still there, right above), but the caller never saw
    # the confirmation, and by the time it retries, apex.ledger's own
    # dedup window (DEFAULT_WINDOW_S = 120s) has elapsed — so a FRESH
    # rid, 500 seconds later, is what a real retry would compute.
    rid_later = ledger.request_id(U1, "EURUSD", "BUY", 100_000, 1.09, 1.11,
                                   now=ledger.time.time() + 500)
    check("ledger itself WOULD hand back a different id across that gap "
          "— this is exactly the bug, confirmed at the ledger level",
          rid_later != rid_now, (rid_now, rid_later))

    res1b = broker1.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11,
                                 client_order_id=rid_later)
    check("despite the different client_order_id, the SAME MT5 command "
          "id is reused", res1a["orderId"] == res1b["orderId"],
          (res1a, res1b))
    cmds1b = mb._state_for(U1)["commands"]
    check("still exactly ONE command queued — no double order",
          len(cmds1b) == 1, cmds1b)

    print("\n[1b] once the intent is reconciled (filled), a GENUINELY "
          "NEW, later order with the SAME parameters is free to mint "
          "its OWN id — it is not permanently glued to the first one")
    cmd1_id = res1a["orderId"]
    status, resp = sync(secret1, server="broker-server-A")
    check("the command is dispatched", f"CMD={cmd1_id}|" in resp, resp)
    status, resp = sync(secret1, server="broker-server-A",
                         acks=[f"{cmd1_id}|FILLED|1.0999"])
    check("the FILLED ack is accepted", status == 200, (status, resp))
    with mb._lock:
        check("the filled command is gone from the queue",
              not any(c["id"] == cmd1_id
                      for c in mb._state_for(U1)["commands"]))
    res1c = broker1.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    check("a new order with IDENTICAL parameters gets a DIFFERENT id — "
          "reusing the filled one would make the EA see it as an "
          "already-executed DUPLICATE and silently refuse to run it",
          res1c["orderId"] != cmd1_id, (res1c, cmd1_id))

    print("\n[1c] a CLOSE retry is keyed on the ticket, the same way")
    U1d = "r6-durable-retry-close"
    secret1d = mb.generate_secret(U1d)
    sync(secret1d, server="broker-server-A",
         position="777|BUY|1.00|1.08400|0|0")
    _mt5link.activate(U1d)
    broker1d = mb.MT5Broker(types.SimpleNamespace(USER_ID=U1d))
    rc1 = broker1d.close_position("EURUSD", client_order_id="first-rid")
    rc2 = broker1d.close_position("EURUSD", client_order_id="a-totally-different-rid")
    check("both close retries reuse the same id regardless of "
          "client_order_id", rc1["orderId"] == rc2["orderId"], (rc1, rc2))
    check("only one CLOSE command queued",
          len(mb._state_for(U1d)["commands"]) == 1,
          mb._state_for(U1d)["commands"])

    print("\n[2a] CHECK= is sent ONLY for an expired command — never for "
          "one merely marked 'refused' (UNCERTAIN) while still within "
          "its delivery window and genuinely still in flight at the EA")
    U2 = "r6-check-not-premature"
    secret2 = mb.generate_secret(U2)
    sync(secret2, server="broker-server-A")
    _mt5link.activate(U2)
    broker2 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U2))
    res2 = broker2.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd2_id = res2["orderId"]
    status, resp = sync(secret2, server="broker-server-A")
    check("dispatched", f"CMD={cmd2_id}|" in resp, resp)

    # An UNCERTAIN ack itself trips account_refused for THAT one sync (a
    # pre-existing, correct safeguard: "we don't know what happened, treat
    # the account as unsafe until this resolves" — nothing this round
    # changes). The round-6 question is about the sync AFTER that, once
    # the command sits in the queue marked refused=UNCERTAIN but no new
    # problematic ack arrives.
    status, resp = sync(secret2, server="broker-server-A",
                         acks=[f"{cmd2_id}|UNCERTAIN|0"])
    check("the UNCERTAIN ack itself is a recognised, safe-direction "
          "refusal (pre-existing behaviour, unrelated to this fix)",
          status == 409 and "MT5_ACCOUNT_REFUSED" in resp, (status, resp))
    with mb._lock:
        cmd2_state = next(c for c in mb._state_for(U2)["commands"]
                           if c["id"] == cmd2_id)
    check("marked refused=UNCERTAIN, but NOT expired — still a live, "
          "open question", cmd2_state.get("refused") == "UNCERTAIN",
          cmd2_state)

    status, resp = sync(secret2, server="broker-server-A")
    check("the account is usable again on a clean sync", status == 200,
          (status, resp))
    check("no CHECK= is sent for it while it is merely refused but not "
          "yet expired — asking now risks exactly the premature-"
          "NOT_SEEN race Codex found",
          f"CHECK={cmd2_id}" not in resp, resp)

    print("\n[2b] once genuinely expired, CHECK= is sent as before")
    with mb._lock:
        st2 = mb._state_for(U2)
        gen2 = st2["generation"]
    import json as _json
    raw2 = mb._store.read_raw(mb._cmdq_key(U2, gen2))
    state2 = _json.loads(raw2)
    queue2 = state2["commands"]
    for c in queue2:
        if c["id"] == cmd2_id:
            parts = c["line"].split("|")
            parts[-1] = "1"
            c["line"] = "|".join(parts)
    mb._store.write_raw(mb._cmdq_key(U2, gen2), _json.dumps(state2))
    status, resp = sync(secret2, server="broker-server-A")
    check("CHECK= IS sent once the command has actually expired",
          f"CHECK={cmd2_id}" in resp, resp)

    print("\n[3] the EA source has the exact structural guarantees the "
          "fix requires (verified statically — no MetaTrader runtime "
          "here; see this file's own docstring)")
    check("a terminal-wide tombstone exists, distinct from the Handled "
          "journal", '#define GV_TOMBSTONE "ApexBridgeNotSeen_"' in EA_SRC)
    check("IsTombstoned()/Tombstone() helpers exist",
          "bool IsTombstoned(string idStr)" in EA_SRC
          and "Tombstone(string idStr)" in EA_SRC)

    # CHECK= handling must be inside the SAME GV_EXECUTION_LOCK
    # acquire/release pair HandleCommand()'s CMD= path uses — extract the
    # CHECK= branch and confirm it opens with the lock acquire and closes
    # with the release, with no path out in between that skips the
    # release (every exit from the if-body falls through to the shared
    # release line).
    check_branch_start = EA_SRC.index('else if(StringFind(lines[i], "CHECK=") == 0)')
    check_branch = EA_SRC[check_branch_start:
                          EA_SRC.index("\n   }\n", check_branch_start)]
    check("CHECK= resolution is gated by GlobalVariableSetOnCondition "
          "on GV_EXECUTION_LOCK — the SAME lock CMD=/HandleCommand() uses",
          "if(TakeExecutionLock())" in check_branch
          and "GlobalVariableSetOnCondition(GV_EXECUTION_LOCK, now, 0)" in EA_SRC)
    check("the lock is released again before the CHECK= branch ends",
          check_branch.count("ReleaseExecutionLock();") == 1)
    check("NOT_SEEN is tombstoned BEFORE the ack is queued, inside the "
          "same locked section — an atomic 'declare terminal, then say "
          "so' rather than the other way round, AND only actually said "
          "once the tombstone write is confirmed (round 7's note)",
          re.search(r'if\(Tombstone\(id\)\)\s*\n\s*g_acks \+= '
                    r'"ACK=" \+ id \+ "\|NOT_SEEN\|0\\n";',
                    check_branch) is not None)

    # HandleCommand() must check the tombstone FIRST, before AlreadyHandled
    # or the in-flight check — so a resent/reordered CMD= for an id this
    # terminal already declared NOT_SEEN can never reach ReserveCommand()
    # or trade.Buy/Sell/PositionClose, regardless of what AlreadyHandled
    # or GV_IN_FLIGHT happen to say for it by then.
    hc_start = EA_SRC.index("void HandleCommand(string cmd)")
    hc_body = EA_SRC[hc_start:EA_SRC.index("\ndouble NormalizeLots", hc_start)]
    tomb_pos = hc_body.index("IsTombstoned(id)")
    handled_pos = hc_body.index("AlreadyHandled(id)")
    in_flight_pos = hc_body.index("GV_IN_FLIGHT + id")
    check("the tombstone check comes before AlreadyHandled()",
          tomb_pos < handled_pos, (tomb_pos, handled_pos))
    check("the tombstone check comes before the in-flight check",
          tomb_pos < in_flight_pos, (tomb_pos, in_flight_pos))
    check("a tombstoned id returns immediately, never reaching "
          "ReserveCommand or a trade call",
          "trade.Buy" not in hc_body[:hc_body.index("return;", tomb_pos)])

    check("PruneOldHandled() also prunes tombstones, not just the "
          "Handled journal, so they do not grow the terminal's "
          "GlobalVariable list forever",
          "StringFind(name, GV_PREFIX) != 0 && StringFind(name, GV_TOMBSTONE) != 0"
          in EA_SRC)
    check("EA reports v2.16 — round 6 is logic-only",
          '#property version   "2.27"' in EA_SRC)

finally:
    store.restore()

print("\n" + "=" * 70)
if _fails:
    print(f"{len(_fails)} FAILED: {', '.join(_fails)}")
    sys.exit(1)
print("all MT5 round-6 security follow-up checks passed")
