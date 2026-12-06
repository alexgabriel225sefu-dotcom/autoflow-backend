"""Codex round-5 review of commit 61d6c12 — three BLOCKING ISSUES. The
round-4 ACCOUNT_SERVER fix is confirmed closed; these three are new fixes
on top of it. EA stays v2.14.

  1. Idempotency must cover the ORDER RETRY, not just _cas_queue's own
     internal CAS loop. The real callers (user_loop.py's force_trade at
     the open/close call sites, and the autonomous loop's own open/close
     call sites) never passed client_order_id, so a retry after a lost
     Redis confirmation minted a brand new id via _new_command_id() —
     which the EA's dedup cannot correlate with the first attempt, so
     both could execute. The fix threads the ALREADY-DETERMINISTIC
     intent id this codebase already computes for exactly this purpose —
     apex.ledger.request_id()/gates.authorize_order()'s and
     gates.authorize_close()'s own rid, keyed on
     user+symbol+side+units+sl+tp (or position/symbol for a close) in a
     time bucket — through to place_order()/close_position() as
     client_order_id at every real call site, instead of leaving the
     bridge to mint a fresh one on every call. Superseded in round 6:
     this rid is STILL time-bucketed, so a retry authorized after the
     bucket expired got a different one after all — see
     test_mt5_round6_security_followups.py's durable, per-intent
     mt5_bridge._stable_command_id(), which the bridge now uses
     internally instead of client_order_id for the actual id. The
     call-site wiring tested below is harmless and kept (it is what a
     future, more specific override would hook into) but no longer the
     mechanism that makes a retry safe.

  2. The round-4 fix for a stuck "delivered, never acknowledged" command
     was ITSELF wrong: it inferred NOT_SEEN from bare expiry alone, but a
     delivered order may have been EXECUTED by the EA with only the ack
     lost — expiry proves nothing about execution. reconcile() no longer
     infers NOT_SEEN from expiry; a delivered-but-unacknowledged command
     now stays queued (and keeps blocking secret regeneration) until
     something authoritative resolves it — specifically, an EXPLICIT
     NOT_SEEN ack from the EA, sent only when its own shared,
     terminal-wide state (the Handled journal and the in-flight
     reservation, both GlobalVariables and so visible to every EA
     instance in the same terminal) proves nothing in this terminal ever
     received or started the command.

  3. A WRONG_SYMBOL/WRONG_POSITION ack used to go through AckCommand(),
     which calls MarkHandled() — writing to the SAME shared "done"
     journal AlreadyHandled() reads. That made the id look handled to
     EVERY EA instance in the terminal, so when the CORRECT chart later
     received the same CMD=, it answered DUPLICATE and never executed
     it — the order was lost for good. Acks that mean "not this chart,
     try another" now go through a new AckRedeliverable() that never
     marks the id handled. On the server side, reconcile() now only
     marks a command delivered=True when it actually passes the
     symbol filter that decides what goes out as CMD= — a command bound
     to a different symbol than the one currently syncing is left
     exactly as it was, not falsely marked delivered.

Run: python3 tests/test_mt5_round5_security_followups.py
"""
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5r5-")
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

EA_SRC = (Path(ROOT) / "mt5" / "ApexBridge.mq5").read_text()


def sync(secret, install="inst-1", login="123456", server="broker-server-A",
         symbol="EURUSD", mode="DEMO", acks=(), position="NONE"):
    body = (f"SECRET={secret}\nINSTALL={install}\nLOGIN={login}\n"
            f"SERVER={server}\nSYMBOL={symbol}\nBID=1.1000\nASK=1.1002\n"
            f"BALANCE=10000\nEQUITY=10000\nMODE={mode}\nPOSITION={position}\n")
    for a in acks:
        body += f"ACK={a}\n"
    return mb.handle_sync(body)


try:
    print("\n[1] the retry-safety mechanism is wired to EVERY real "
          "user_loop.py call site, not left for the bridge to improvise")
    import apex.user_loop as _ul
    ul_src = Path(_ul.__file__).read_text()
    for marker, label in (
            ("return broker.close_position(symbol, client_order_id=rid), True",
             "the generic authorize_close()-gated close wrapper"),
            ("broker.close_position(symbol, client_order_id=_prid)",
             "the protective-stop close"),
            ("broker.close_position(_nsym, client_order_id=_nrid)",
             "the news-exit close"),
            ("broker.place_order(action, units, symbol, sl=sl_price, "
             "tp=tp_price, client_order_id=_rid)",
             "the autonomous loop's own open"),
            ("client_order_id=_rid)", "force_trade's open (via gates' rid)"),
            ("broker.close_position(sym, client_order_id=_close_rid)",
             "force_close's close"),
            ("broker.close_position(sym, client_order_id=_rid) or {}",
             "the emergency sweep's close"),
    ):
        check(f"{label} passes client_order_id", marker in ul_src, marker)

    print("\n[1b] that id is apex.ledger's own deterministic, "
          "signal/position-keyed intent id — not a fresh random one per "
          "call — so a retry of the SAME intent reuses the SAME MT5 "
          "command id end to end")
    U1 = "r5-retry-idempotent"
    secret1 = mb.generate_secret(U1)
    sync(secret1, server="broker-server-A")
    _mt5link.activate(U1)
    broker1 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U1))

    rid_a = ledger.request_id(U1, "EURUSD", "BUY", 100_000, 1.09, 1.11)
    res1a = broker1.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11,
                                 client_order_id=rid_a)
    # The SAME intent, computed again independently — exactly what a
    # retrying caller does: it does not remember the first call's
    # orderId, it recomputes the same deterministic id from the signal.
    rid_b = ledger.request_id(U1, "EURUSD", "BUY", 100_000, 1.09, 1.11)
    check("ledger.request_id() is deterministic for the same intent",
          rid_a == rid_b, (rid_a, rid_b))
    res1b = broker1.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11,
                                 client_order_id=rid_b)
    check("both attempts report the SAME MT5 command id",
          res1a["orderId"] == res1b["orderId"], (res1a, res1b))
    cmds1 = mb._state_for(U1)["commands"]
    check("only ONE command reached the durable queue — no double order",
          len(cmds1) == 1, cmds1)

    print("\n[2] a delivered command with no ack at all stays queued "
          "(verified already in test_mt5_round4_security_followups.py's "
          "section 3 — the round-5 fix removed the mere-expiry inference) "
          "— here we verify the EXPLICIT, EA-confirmed NOT_SEEN path "
          "actually resolves it")
    U2 = "r5-explicit-not-seen"
    secret2 = mb.generate_secret(U2)
    sync(secret2, server="broker-server-A")
    _mt5link.activate(U2)
    broker2 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U2))
    res2 = broker2.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd2_id = res2["orderId"]
    status, resp = sync(secret2, server="broker-server-A")
    check("the command is dispatched", f"CMD={cmd2_id}|" in resp, resp)

    # Still well within its expiry window — an EXPLICIT NOT_SEEN ack from
    # the EA (its own authoritative "nothing in this terminal ever saw
    # this id" answer) must resolve it immediately, with no need to wait
    # for expiry at all.
    status, resp = sync(secret2, server="broker-server-A",
                         acks=[f"{cmd2_id}|NOT_SEEN|0"])
    check("a sync carrying an explicit NOT_SEEN ack is accepted",
          status == 200, (status, resp))
    with mb._lock:
        remaining2 = [c for c in mb._state_for(U2)["commands"]
                      if c["id"] == cmd2_id]
    check("the EXPLICITLY not-seen command is now gone from the queue",
          remaining2 == [], remaining2)
    try:
        mb.generate_secret(U2)
        check("regeneration now succeeds once the EA confirmed NOT_SEEN",
              True)
    except mb.PendingCommands as exc:
        check("regeneration now succeeds once the EA confirmed NOT_SEEN",
              False, str(exc))

    print("\n[2b] the EA only sends that explicit NOT_SEEN when its own "
          "shared state proves it never received or started the command "
          "— never a guess, and never while truly in flight")
    check("CHECK= handling answers DUPLICATE for a handled id (unchanged)",
          'g_acks += "ACK=" + id + "|DUPLICATE|0\\n";' in EA_SRC)
    check("CHECK= handling answers NOT_SEEN only when NEITHER handled NOR "
          "in-flight — an authoritative terminal-wide answer, not a guess",
          'else if(!GlobalVariableCheck(GV_IN_FLIGHT + id))' in EA_SRC
          and 'g_acks += "ACK=" + id + "|NOT_SEEN|0\\n";' in EA_SRC)

    print("\n[3] WRONG_SYMBOL/WRONG_POSITION never mark the id as handled "
          "in the shared journal, so the correct chart can still execute "
          "it later instead of seeing a false DUPLICATE")
    check("a non-marking AckRedeliverable() exists",
          "void AckRedeliverable(string id, string status)" in EA_SRC)
    check("AckRedeliverable() does NOT call MarkHandled — that is the "
          "whole point of not using AckCommand() here",
          "MarkHandled" not in EA_SRC.split(
              "void AckRedeliverable(string id, string status)")[1].split(
              "}")[0])
    check("WRONG_SYMBOL now acks through AckRedeliverable, not AckCommand",
          'AckRedeliverable(id, "WRONG_SYMBOL")' in EA_SRC)
    check("WRONG_POSITION now acks through AckRedeliverable, not AckCommand",
          'AckRedeliverable(id, "WRONG_POSITION")' in EA_SRC)
    check("the EA stays on v2.14 — this round is logic-only, no new "
          "wire fields",
          '#property version   "2.14"' in EA_SRC)

    print("\n[3b] the server only marks a command delivered=True when it "
          "actually passes the symbol filter that decides the CMD= "
          "output — never for a symbol it is not about to send")
    U3 = "r5-delivered-gated-on-symbol"
    secret3 = mb.generate_secret(U3)
    sync(secret3, server="broker-server-A", symbol="EURUSD")
    _mt5link.activate(U3)
    broker3 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U3))
    res3 = broker3.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd3_id = res3["orderId"]

    status, resp = sync(secret3, server="broker-server-A", symbol="GBPUSD")
    check("not delivered to the mismatched-symbol sync", f"CMD={cmd3_id}|"
          not in resp, resp)
    with mb._lock:
        cmd3_after = next(c for c in mb._state_for(U3)["commands"]
                           if c["id"] == cmd3_id)
    check("the command's own delivered flag is still False — the server "
          "never claimed it was sent when it was not",
          cmd3_after.get("delivered") is not True, cmd3_after)

    status, resp = sync(secret3, server="broker-server-A", symbol="EURUSD")
    check("the matching chart gets it, and NOW delivered is set",
          f"CMD={cmd3_id}|" in resp, resp)
    with mb._lock:
        cmd3_final = next(c for c in mb._state_for(U3)["commands"]
                           if c["id"] == cmd3_id)
    check("delivered is True only once it was actually included in a "
          "response", cmd3_final.get("delivered") is True, cmd3_final)

finally:
    store.restore()

print("\n" + "=" * 70)
if _fails:
    print(f"{len(_fails)} FAILED: {', '.join(_fails)}")
    sys.exit(1)
print("all MT5 round-5 security follow-up checks passed")
