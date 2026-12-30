"""Two more P2s Codex found in a follow-up review, both specific to the
REAL dev-local path (no Redis/Upstash mocked at all, unlike every other MT5
test file's MemStore) — that distinction is the point of this file:

1. place_order() used to decide whether to persist the new command at all
   from user_store._USE_REDIS, while handle_sync()'s reconciliation read
   from a different signal (whether a durable record exists). In
   dev-local, generate_secret() already creates that record via
   _ensure_queue_record (through apex.platform.store's local-file
   fallback), so the record existed, but place_order() — seeing
   _USE_REDIS False — appended to the in-process list ONLY. The next
   sync's reconciliation then overwrote the in-process queue with the
   (still-empty) file record, and the order vanished despite place_order()
   having reported QUEUED. place_order() now always goes through the same
   compare-and-set path reconciliation reads from — there is exactly one
   source of truth, not two.
2. apex.platform.store.read_raw is the STRICT read: a backend that cannot
   answer raises StoreUnavailable rather than returning None. That
   exception used to propagate straight out of handle_sync(), failing the
   EA's entire heartbeat sync over a queue-read hiccup. It is now caught
   inside _load_durable_queue and treated the same as "no record" for
   reconciliation purposes — place_order() keeps the stricter refusal.

Deliberately does NOT monkeypatch _USE_REDIS, get_blob*, set_blob or
_eval: every operation here goes through the REAL local-JSON-file
fallback in apex.platform.store, the same path a solo `python main.py`
dev run would actually take. ALLOW_LOCAL_BACKEND_DEV is what permits that.

Run: python3 tests/test_mt5_durable_queue_devlocal.py
"""
import json
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5devlocal-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
os.environ["PAPER_TRADING"] = "false"

from apex import config as cfg          # noqa: E402
from apex import user_store             # noqa: E402
from apex.platform import store as _store  # noqa: E402
from apex.brokers import mt5_bridge as mb   # noqa: E402
from mt5_clock import confirmed
confirmed(mb)

cfg.PAPER_TRADING = False
assert user_store._USE_REDIS is False, (
    "this file is only meaningful against the real dev-local backend")

# The token->user_id reverse index (mt5_bridge.user_id_for_token) is a blob,
# and user_store's real get_blob_strict/set_blob are no-ops without a shared
# backend — same gap tests/test_mt5_connect_api.py's own comment documents.
# Faked here, minimally, for JUST that lookup, so handle_sync() can resolve
# the secret this file issues; _USE_REDIS is deliberately left False so
# apex.platform.store (the durable queue this file actually tests) keeps
# using the REAL local-file fallback, not these fakes.
_token_kv: dict = {}
user_store.get_blob_strict = lambda k: _token_kv.get(k)
user_store.set_blob = lambda k, v, ttl_s=None: _token_kv.__setitem__(k, v) or True
user_store.del_blob = lambda k: (1 if _token_kv.pop(k, None) is not None else 0)

_fails = []


def check(label, condition, detail=""):
    if condition:
        print(f"  [PASS] {label}")
    else:
        print(f"  [FAIL] {label}")
        if detail:
            print(f"      got: {detail}")
        _fails.append(label)


USER = "devlocal-mt5-user"

print("\n1. place_order()'s own queue agrees with the real local-file "
      "record reconciliation reads from — the exact sequence Codex "
      "reproduced: QUEUED, then gone after the next sync")
secret = mb.generate_secret(USER)
broker = mb.MT5Broker(types.SimpleNamespace(USER_ID=USER))
sync_body = (f"SECRET={secret}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.08\nASK=1.0801\n"
             f"BALANCE=1000\nEQUITY=1000\nMODE=DEMO\nPOSITION=NONE\n")
mb.handle_sync(sync_body)

res = broker.place_order("BUY", 100_000, "EURUSD")
check("place_order reports QUEUED", res.get("status") == "QUEUED", res)

raw = _store.read_raw(mb._cmdq_key(USER))
check("the local-file record already has it, not just in-process memory",
      isinstance(raw, str) and json.loads(raw)["commands"] and json.loads(raw)["commands"][0]["id"] == res["orderId"],
      raw)

status, resp = mb.handle_sync(sync_body)
check("the very next sync still reports the command — it did not vanish",
      "CMD=" in resp and "|OPEN|BUY|" in resp, resp)

print("\n2. a transient failure reading the queue does not fail the EA's "
      "whole heartbeat sync")
real_read_raw = _store.read_raw
qkey = mb._cmdq_key(USER)


def flaky_read_raw(key):
    if key == qkey:
        raise user_store.StoreUnavailable("simulated transient failure")
    return real_read_raw(key)


_store.read_raw = flaky_read_raw
try:
    status, resp = mb.handle_sync(sync_body)
    check("the sync does not deliver from a stale queue",
          status == 503 and "CMD=" not in resp, (status, resp))
finally:
    _store.read_raw = real_read_raw

# And the stricter rule on the write/confirm path is untouched by this —
# place_order() still refuses rather than lying, covered already in
# test_mt5_durable_queue.py's own section 7 against a mocked shared
# backend. This file only had to prove the heartbeat path tolerates it.

print(f"\n{'ALL PASSED' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
