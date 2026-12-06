"""The remaining P1 from Codex's review of commit a38a1e3/44d712a: one
bridge secret pasted into TWO EA terminals let both sync and dispatch the
same server-queued command, each with its own ApexBridgeDone_* dedup store
with no idea the other terminal existed — a real duplicate-order path.

Fixed in 2.14 on both sides: the EA now sends a persistent per-terminal
INSTALL= id on every sync (mt5/ApexBridge.mq5's GetInstallId, backed by a
GlobalVariable so it survives an EA/terminal restart). The server
(apex.brokers.mt5_bridge.handle_sync) binds a secret to whichever
install_id syncs with it FIRST, and refuses every later sync from a
DIFFERENT install_id outright — never silently re-binding to "whoever
synced most recently". The only way to move a secret to a new terminal is
to regenerate it (mt5_link.connect()), which clears the binding.

A sync with no INSTALL= line at all (a pre-2.14 EA) is refused too, with
its own distinct code, rather than being treated as a valid claim on the
secret.

Run: python3 tests/test_mt5_install_binding.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5install-")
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


# mt5_bridge's reverse secret->user_id index is a blob; the dev-local
# backend (no Redis/Upstash configured) never resolves one through
# get_blob_strict, so this is patched in the same way
# tests/test_mt5_connect_api.py's own comment explains. load/update are
# left as the real local-JSON backend.
import apex.user_store as us                                 # noqa: E402
_blobs: dict = {}
us.get_blob_strict = lambda k: _blobs.get(k)
us.set_blob = lambda k, v, ttl_s=None: _blobs.__setitem__(k, v) or True
us.del_blob = lambda k: (1 if _blobs.pop(k, None) is not None else 0)

from apex.brokers import mt5_bridge as mb                    # noqa: E402

USER = "install-binding-user"


def sync(secret, install, mode="DEMO"):
    body = f"SECRET={secret}\n"
    if install is not None:
        body += f"SESSION=test-session\nINSTALL={install}\nLOGIN=123456\n"
    body += (f"SYMBOL=EURUSD\nBID=1.1\nASK=1.1\nBALANCE=100\nEQUITY=100\n"
             f"MODE={mode}\n")
    return mb.handle_sync(body)


try:
    secret = mb.generate_secret(USER)

    print("\n[1] a pre-2.14 EA (no INSTALL= line at all) is refused, not "
          "silently accepted as this secret's install")
    status, resp = sync(secret, None)
    check("refused", status == 400, (status, resp))
    check("with the upgrade-required code",
          resp.startswith("ERR=upgrade_required"), resp)

    print("\n[2] the FIRST terminal to sync with INSTALL= binds the secret")
    status, resp = sync(secret, "terminal-A")
    check("200 OK", status == 200 and resp.startswith("OK"), (status, resp))
    from apex import user_store as us2
    generation = us2.load(USER)["mt5_generation"]
    binding_key = mb._binding_key(USER, generation)
    check("the binding is recorded",
          mb._store.read_raw(binding_key) == "terminal-A",
          us2.load(USER))

    print("\n[3] the SAME terminal syncing again is unaffected")
    status, resp = sync(secret, "terminal-A")
    check("still 200 OK", status == 200 and resp.startswith("OK"), (status, resp))

    print("\n[4] a DIFFERENT terminal pasting the SAME secret is refused "
          "outright — this is the actual fix for the duplicate-order path")
    status, resp = sync(secret, "terminal-B")
    check("refused", status == 409, (status, resp))
    check("with the install-mismatch code",
          resp.startswith("ERR=install_mismatch"), resp)
    check("the binding is still terminal-A, never overwritten by the "
          "mismatched attempt",
          mb._store.read_raw(binding_key) == "terminal-A", us2.load(USER))

    print("\n[5] terminal-A keeps working while terminal-B stays refused — "
          "the state the duplicate-order bug needed, now impossible")
    status_a, resp_a = sync(secret, "terminal-A")
    status_b, resp_b = sync(secret, "terminal-B")
    check("A: 200", status_a == 200, (status_a, resp_a))
    check("B: still 409", status_b == 409, (status_b, resp_b))

    print("\n[6] regenerating the secret is the ONLY way to move the "
          "binding — never a later sync 'winning'")
    new_secret = mb.generate_secret(USER)
    old_status, old_resp = sync(secret, "terminal-A")
    check("the old secret is dead", old_status == 403, (old_status, old_resp))
    status, resp = sync(new_secret, "terminal-B")
    check("terminal-B can now bind the NEW secret",
          status == 200 and resp.startswith("OK"), (status, resp))
    check("the new binding is terminal-B",
          mb._store.read_raw(mb._binding_key(USER, us2.load(USER)["mt5_generation"])) == "terminal-B", us2.load(USER))
    status, resp = sync(new_secret, "terminal-A")
    check("terminal-A is now the one refused on the NEW secret",
          status == 409 and resp.startswith("ERR=install_mismatch"),
          (status, resp))

    print("\n[7] disconnect() clears the binding too, same as connect()")
    mb.revoke(USER)
    check("active generation cleared", us2.load(USER).get("mt5_generation") == "",
          us2.load(USER))

except AssertionError as e:
    check("unexpected assertion", False, str(e))

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 install-binding checks passed.")
