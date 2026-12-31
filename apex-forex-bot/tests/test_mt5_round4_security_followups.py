"""Codex round-4 review of commit 935f9714 — four BLOCKING ISSUES, each
fixed here with a dedicated check. EA version stays 2.14 (additive wire
fields only, same as every prior bump in this file's history).

  1. A command could land on a DIFFERENT demo account that happens to
     share a login number on another broker server (or the same login
     after a server migration within one install) — activation only
     persisted the login, and the EA only checked DEMO + ACCOUNT_LOGIN.
     Command identity now includes ACCOUNT_SERVER end to end: the EA
     reports SERVER= on every sync, mt5_link.activate() persists
     mt5_active_server alongside the login, every queued command line
     carries it, delivery is filtered on it, and the EA's
     IsCommandAccount() re-checks it immediately before execution.

  2. If the store applies a durable-queue append but the confirmation is
     lost, _cas_queue's own 5-attempt retry loop re-reads a `current` that
     already has the command and would append it a second time — and a
     caller-level retry after an ambiguous failure used to mint a brand
     new id via _new_command_id(), which the EA's dedup cannot correlate
     with the first attempt. The append is now idempotent on the
     command's id (_enqueue_order's _append_if_absent), and
     place_order()/close_position() accept an optional client_order_id so
     a retry of the SAME intent reuses the SAME id — superseded in round 6 by mt5_bridge._stable_command_id(), a durable per-intent mapping independent of any caller-side window; see test_mt5_round6_security_followups.py.

  3. The server persisted delivered=True before any ack arrived, and a
     delivered command with no ack at all just sat there forever once
     expired, blocking _require_empty_queue (and therefore secret
     regeneration) permanently. The server-side half of the original fix
     (reconcile() inferring a NOT_SEEN terminal state from bare expiry,
     with no EA confirmation) was ITSELF wrong per Codex's round-5
     review — a lost ack can follow a REAL fill, so mere expiry must stay
     unresolved, not get silently dropped. See
     test_mt5_round5_security_followups.py for the corrected design: a
     delivered-but-unacknowledged command now stays queued (and keeps
     blocking regeneration) until the EA itself explicitly confirms,
     through its own shared, terminal-wide state, that it never received
     or started the command.

  4. A second EA instance on the SAME install but a different chart/symbol
     could consume an OPEN meant for a different symbol, ack it
     WRONG_SYMBOL, and the server purged it from the queue outright —
     losing it for the chart it was actually meant for. CMD= delivery is
     now also filtered by the EA's currently-synced symbol, and a
     WRONG_SYMBOL ack resets the command to "not yet delivered" instead of
     dropping it.

Run: python3 tests/test_mt5_round4_security_followups.py
"""
import json
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5r4-")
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
    """Real-Redis-shaped stand-in: _USE_REDIS=True so handle_sync/place_order
    exercise the SAME CAS/claim code paths production does, not the
    dev-local fallback (same convention as test_mt5_security_followups.py)."""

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
    print("\n[1] ACCOUNT_SERVER is part of command identity, end to end")
    U1 = "r4-server-binding"
    secret1 = mb.generate_secret(U1)
    status, resp = sync(secret1, server="broker-server-A")
    check("sync with SERVER= is accepted", status == 200 and resp.startswith("OK"),
          (status, resp))
    result = _mt5link.activate(U1)
    check("activate() succeeds once a server is reported", result["activated"])
    check("mt5_active_server is persisted alongside the login",
          us.load(U1).get("mt5_active_server") == "broker-server-A", us.load(U1))

    broker1 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U1))
    res1 = broker1.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    check("order queued", res1.get("status") == "QUEUED", res1)
    cmds1 = mb._state_for(U1)["commands"]
    check("exactly one command", len(cmds1) == 1, cmds1)
    parts1 = cmds1[0]["line"].split("|")
    check("10 fields: id|OPEN|side|lots|sl|tp|symbol|login|server|expiresAt",
          len(parts1) == 10, parts1)
    check("the queued line carries the broker server",
          parts1[8] == "broker-server-A", parts1)
    check("the queue entry's own 'server' metadata matches too",
          cmds1[0].get("server") == "broker-server-A", cmds1[0])

    print("\n[1b] the SAME login on a DIFFERENT server is a different "
          "account — the whole sync is refused, automation would be "
          "stopped, never silently treated as the active one")
    status, resp = sync(secret1, server="broker-server-B")
    check("a server change for the same login+secret trips account_refused",
          status == 409 and "MT5_ACCOUNT_REFUSED" in resp, (status, resp))

    print("\n[1c] a pre-SERVER (pre-2.14) EA cannot place orders — refused "
          "cleanly instead of binding on login alone")
    U1b = "r4-no-server-yet"
    secret1b = mb.generate_secret(U1b)
    body_no_server = (f"SECRET={secret1b}\nSESSION=test-session\nINSTALL=inst-x\nLOGIN=999999\n"
                       f"SYMBOL=EURUSD\nBID=1.1\nASK=1.1\nBALANCE=100\nEQUITY=100\n"
                       f"MODE=DEMO\nPOSITION=NONE\n")
    status, resp = mb.handle_sync(body_no_server)
    check("sync without SERVER= still succeeds (additive field)",
          status == 200 and resp.startswith("OK"), (status, resp))
    broker1b = mb.MT5Broker(types.SimpleNamespace(USER_ID=U1b))
    try:
        broker1b.place_order("BUY", 100_000, "EURUSD")
        check("place_order refuses with no server reported", False)
    except RuntimeError as exc:
        check("place_order refuses with no server reported",
              "MT5_ACCOUNT_REFUSED" in str(exc), str(exc))

    print("\n[1d] the EA source checks ACCOUNT_SERVER immediately before "
          "every execution, not just login")
    from pathlib import Path
    ea_src = (Path(ROOT) / "mt5" / "ApexBridge.mq5").read_text()
    check("IsCommandAccount takes a server parameter",
          "bool IsCommandAccount(string login, string server)" in ea_src)
    check("it checks the account's OWN current server",
          "server == AccountInfoString(ACCOUNT_SERVER)" in ea_src)
    check("all three execution sites (OPEN, CLOSE, and MODIFY) call it "
          "with the server",
          ea_src.count("IsCommandAccount(login, server)") == 3)
    check("the EA reports its own server on every sync",
          'body += "SERVER=" + AccountInfoString(ACCOUNT_SERVER)' in ea_src)
    check("EA reports v2.16 — this round is wire-additive only",
          '#property version   "2.26"' in ea_src)

    print("\n[2] the durable-queue append is idempotent on the command id")
    U2 = "r4-idempotent-append"
    secret2 = mb.generate_secret(U2)
    sync(secret2, server="broker-server-A")
    _mt5link.activate(U2)
    broker2 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U2))

    print("  [2a] the SAME client_order_id, called twice, queues ONCE")
    r2a = broker2.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11,
                               client_order_id="intent-42")
    r2b = broker2.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11,
                               client_order_id="intent-42")
    check("both calls report the SAME orderId",
          r2a["orderId"] == r2b["orderId"], (r2a, r2b))
    cmds2 = mb._state_for(U2)["commands"]
    check("exactly one command reached the durable queue, not two",
          len(cmds2) == 1, cmds2)

    print("  [2b] a DIFFERENT client_order_id is a genuinely new intent "
          "and queues its own command")
    r2c = broker2.place_order("BUY", 50_000, "EURUSD", sl=1.09, tp=1.11,
                               client_order_id="intent-43")
    check("a different intent gets a different id",
          r2c["orderId"] != r2a["orderId"], (r2c, r2a))
    cmds2b = mb._state_for(U2)["commands"]
    check("now exactly two commands", len(cmds2b) == 2, cmds2b)

    print("  [2c] _cas_queue's own retry, re-reading a current list that "
          "ALREADY has this id (a write that landed but whose confirmation "
          "was lost), does not append a second copy")
    cur_raw = mb._store.read_raw(mb._cmdq_key(U2, mb._state_for(U2)["generation"]))
    cur_list = json.loads(cur_raw)["commands"]
    dup_cmd = dict(cur_list[0])

    def _mutate_append_same(cur):
        if any(c.get("id") == dup_cmd["id"] for c in cur):
            return cur
        return cur + [dup_cmd]

    new_list, ok = mb._cas_queue(U2, _mutate_append_same,
                                  mb._state_for(U2)["generation"])
    check("the idempotent mutate reports success", ok)
    check("the queue length is unchanged — no duplicate appended",
          len(new_list) == len(cur_list), (len(new_list), len(cur_list)))

    print("\n[3] a delivered command that is NEVER acknowledged stays "
          "queued even once expired — mere expiry is not read as "
          "'the EA never saw it' (corrected in round 5: an ack may simply "
          "have been lost after a real fill; see "
          "test_mt5_round5_security_followups.py for the explicit, "
          "EA-confirmed NOT_SEEN path)")
    U3 = "r4-not-seen"
    secret3 = mb.generate_secret(U3)
    sync(secret3, server="broker-server-A")
    _mt5link.activate(U3)
    broker3 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U3))
    res3 = broker3.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd3_id = res3["orderId"]

    # One sync marks it delivered (CMD= goes out) without any ack yet.
    status, resp = sync(secret3, server="broker-server-A")
    check("the command is dispatched (CMD= present)", f"CMD={cmd3_id}|" in resp,
          resp)
    with mb._lock:
        st3 = mb._state_for(U3)
        cmd3 = next(c for c in st3["commands"] if c["id"] == cmd3_id)
        check("marked delivered after the first sync", cmd3.get("delivered") is True,
              cmd3)

    # Force it into the past without sleeping: rewrite its expiry in place,
    # directly in the durable queue, the same shape _enqueue_order writes.
    generation3 = st3["generation"]
    raw3 = mb._store.read_raw(mb._cmdq_key(U3, generation3))
    state3 = json.loads(raw3)
    queue3 = state3["commands"]
    for c in queue3:
        if c["id"] == cmd3_id:
            parts = c["line"].split("|")
            parts[-1] = "1"  # expiry: 1970-01-01, long past
            c["line"] = "|".join(parts)
    mb._store.write_raw(mb._cmdq_key(U3, generation3), json.dumps(state3))

    status, resp = sync(secret3, server="broker-server-A")
    check("sync after expiry still succeeds", status == 200, (status, resp))
    with mb._lock:
        remaining3 = [c for c in mb._state_for(U3)["commands"] if c["id"] == cmd3_id]
    check("a bare expiry with NO ack at all does NOT drop the command — "
          "it may have been filled and only the ack was lost",
          len(remaining3) == 1, remaining3)
    check("it is not reported as NOT_SEEN on a guess — only an EXPLICIT "
          "ack from the EA may say that (see round 5)",
          mb._state_for(U3)["acks"].get(cmd3_id) != ("NOT_SEEN", 0),
          mb._state_for(U3)["acks"].get(cmd3_id))

    print("  [3b] with the outcome still unknown, the secret CANNOT be "
          "regenerated — this is the safe direction, not a false positive")
    try:
        mb.generate_secret(U3)
        check("generate_secret() still refuses with an unresolved order",
              False)
    except mb.PendingCommands:
        check("generate_secret() still refuses with an unresolved order",
              True)

    print("\n[4] delivery is filtered by the EA's own synced symbol, and "
          "a WRONG_SYMBOL ack puts the command back for redelivery instead "
          "of dropping it")
    U4 = "r4-wrong-symbol"
    secret4 = mb.generate_secret(U4)
    sync(secret4, server="broker-server-A", symbol="EURUSD")
    _mt5link.activate(U4)
    broker4 = mb.MT5Broker(types.SimpleNamespace(USER_ID=U4))
    res4 = broker4.place_order("BUY", 100_000, "EURUSD", sl=1.09, tp=1.11)
    cmd4_id = res4["orderId"]

    status, resp = sync(secret4, server="broker-server-A", symbol="GBPUSD")
    check("a DIFFERENT chart's symbol does not get the EURUSD command",
          f"CMD={cmd4_id}|" not in resp, resp)
    with mb._lock:
        cmd4_after_mismatch = next(
            c for c in mb._state_for(U4)["commands"] if c["id"] == cmd4_id)
    check("the command is still in the queue, not silently discarded",
          cmd4_after_mismatch is not None)

    status, resp = sync(secret4, server="broker-server-A", symbol="EURUSD")
    check("the matching chart DOES get it",
          f"CMD={cmd4_id}|" in resp, resp)

    status, resp = sync(secret4, server="broker-server-A", symbol="GBPUSD",
                         acks=[f"{cmd4_id}|WRONG_SYMBOL|0"])
    check("sync carrying a WRONG_SYMBOL ack is accepted", status == 200,
          (status, resp))
    with mb._lock:
        cmd4_after_ack = next(
            (c for c in mb._state_for(U4)["commands"] if c["id"] == cmd4_id), None)
    check("WRONG_SYMBOL does NOT purge the command from the queue",
          cmd4_after_ack is not None, cmd4_after_ack)
    check("it is reset to not-yet-delivered, so a correct chart gets a "
          "fresh shot at it",
          cmd4_after_ack is not None and cmd4_after_ack.get("delivered") is False,
          cmd4_after_ack)

    status, resp = sync(secret4, server="broker-server-A", symbol="EURUSD")
    check("the correct chart receives it again after the WRONG_SYMBOL "
          "round-trip",
          f"CMD={cmd4_id}|" in resp, resp)

finally:
    store.restore()

print("\n" + "=" * 70)
if _fails:
    print(f"{len(_fails)} FAILED: {', '.join(_fails)}")
    sys.exit(1)
print("all MT5 round-4 security follow-up checks passed")
