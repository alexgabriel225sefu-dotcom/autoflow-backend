"""The P1 from Codex's review of commit a38a1e3: platform_server.py's
/api/mt/sync — the MT5 EA's heartbeat — was bearer-secret authenticated but
never went through the platform rate limiter at all. A holder of one secret,
or a flood of invented ones, could send unbounded 1 MB requests, each parsed
and stored, with ACK lines free to remove queued commands as fast as they
arrived.

This tests `apex.platform.ratelimit.check_mt5_sync` directly — the piece
platform_server._mt5_sync now calls before doing any work — rather than the
HTTP layer, the same way test_ratelimit_fail_closed.py tests `check()`
directly rather than spinning up a real server.

Run: python3 tests/test_mt5_sync_rate_limit.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5rl-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
os.environ["RATE_LIMIT_STORE"] = "memory"
# Small limits so the test does not need hundreds of calls to prove the
# ceiling exists.
os.environ["RL_A4T_MT5_SYNC_PER_MIN"] = "3"
os.environ["RL_A4T_MT5_SYNC_ADDR_PER_MIN"] = "5"

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' — ' + str(detail)) if detail else ''}")
        print(f"  FAIL {name} {detail}")


from apex.platform import ratelimit as RL                    # noqa: E402

try:
    print("\n[1] a secret's own budget is enforced")
    RL.reset_all()
    secret = "ea-secret-one"
    for i in range(3):
        ok, bucket, wait = RL.check_mt5_sync(secret, client_key=f"10.0.0.{i+1}")
        check(f"sync {i+1}/3 allowed", ok is True, f"{bucket} {wait}")
    ok, bucket, wait = RL.check_mt5_sync(secret, client_key="10.0.0.9")
    check("the 4th sync for the same secret is refused",
          ok is False and bucket == "mt5_sync" and wait >= 1, f"{ok} {bucket} {wait}")

    print("\n[2] a DIFFERENT secret has its own, separate budget")
    RL.reset_all()
    RL.check_mt5_sync("secret-a", client_key="10.0.1.1")
    RL.check_mt5_sync("secret-a", client_key="10.0.1.1")
    ok, _b, _w = RL.check_mt5_sync("secret-b", client_key="10.0.1.1")
    check("a different secret is not throttled by secret-a's usage",
          ok is True)

    print("\n[3] the per-address floor counts even junk/unknown secrets, so "
          "a flood of invented SECRET= lines cannot buy unlimited budget")
    RL.reset_all()
    addr = "10.0.2.1"
    allowed_count = 0
    for i in range(6):
        ok, bucket, wait = RL.check_mt5_sync(f"junk-{i}", client_key=addr)
        if ok:
            allowed_count += 1
        else:
            check("the address floor refusal names its own bucket",
                  bucket == "mt5_sync_addr", bucket)
            break
    check("the address floor caps a flood of distinct junk secrets at 5",
          allowed_count == 5, allowed_count)

    print("\n[4] no client_key (e.g. a test caller) still enforces the "
          "per-secret budget")
    RL.reset_all()
    s2 = "no-addr-secret"
    for i in range(3):
        ok, _b, _w = RL.check_mt5_sync(s2)
        check(f"sync {i+1}/3 allowed with no client_key", ok is True)
    ok, bucket, _w = RL.check_mt5_sync(s2)
    check("the 4th is refused even with no client_key",
          ok is False and bucket == "mt5_sync")

    print("\n[5] a broken limiter fails CLOSED here (unlike read buckets) — "
          "this route only ever writes a snapshot and can consume ACKs")
    RL.reset_all()
    saved = RL.LIMITERS["mt5_sync"].check

    def _boom(_key):
        raise RuntimeError("limiter exploded")
    RL.LIMITERS["mt5_sync"].check = _boom
    try:
        ok, bucket, wait = RL.check_mt5_sync("secret-c", client_key="10.0.3.1")
        check("refused when the limiter raises",
              ok is False and bucket == RL.UNAVAILABLE and wait >= 1,
              f"{ok} {bucket} {wait}")
    finally:
        RL.LIMITERS["mt5_sync"].check = saved

finally:
    RL.reset_all()

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 sync rate-limit checks passed.")
