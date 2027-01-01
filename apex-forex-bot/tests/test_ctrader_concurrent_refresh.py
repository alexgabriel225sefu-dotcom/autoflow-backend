"""Two concurrent callers must not race cTrader's token refresh.

THE BUG THIS FILE EXISTS TO CATCH

`ctrader_link.access_token_for` is the ONE place anything server-side reads
a platform client's cTrader access token, refreshing it near expiry. Near
that expiry window, more than one caller can legitimately ask for it at
close to the same moment: a browser tab's dashboard poll, a second tab, and
the background automation loop's own tick all call into the same read path
(`get_ctrader_connection` -> `access_token_for`) for the same user.

cTrader, like most OAuth2 providers, ROTATES the refresh token on every use
and does not guarantee a grace window for the one it just replaced. Before
this fix, `access_token_for` read the record, decided the token needed
refreshing, and called the broker's refresh endpoint with NO lock around
that critical section. Two callers landing in that window at once both read
the SAME (about-to-expire) refresh token and both call the broker with it.
Whichever call's response the broker processes second sees an already-used
refresh token and fails it — which this module turns into
`LinkError("REFRESH_FAILED")`, which `broker_read._open` turns into a
client-facing "the cTrader authorisation has expired — reconnect the
account". That is a FALSE alarm on a perfectly healthy session: confusing in
the dashboard, and a wasted, rejected call against the broker's own token
endpoint. The fix serialises the refresh critical section per user and has
the loser of the race re-read the (now fresh) record instead of also calling
the broker.

Run: python3 tests/test_ctrader_concurrent_refresh.py
"""
import os
import shutil
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_TMP = tempfile.mkdtemp(prefix="a4t-ctrefresh-")
os.environ["DATA_DIR"] = _TMP
os.environ["ALLOW_LOCAL_BACKEND_DEV"] = "true"
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
os.environ["CTRADER_REDIRECT_URI"] = "https://apex4traders.test/api/v1/ctrader/callback"
from cryptography.fernet import Fernet  # noqa: E402
os.environ["TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ.pop("ALLOW_PLAINTEXT_DEV_STORAGE", None)
os.environ.pop("TELEGRAM_BOT_TOKEN", None)

from apex import user_store  # noqa: E402
from apex.platform import ctrader_link as L  # noqa: E402

_fails = []


def check(name, cond, detail=""):
    print(f"  ok   {name}" if cond else f"  FAIL {name} {detail}")
    if not cond:
        _fails.append(name)


USER = "dddddddd-4444-4444-8444-dddddddddddd"
T0 = 10_000_000


class SingleUseRefresher:
    """Simulates a broker that rotates refresh tokens and rejects a token
    once it has been consumed — the real-world condition the race exposes."""

    def __init__(self, start_refresh):
        self.used = set()
        self.calls = 0
        self.next_token = start_refresh
        self.lock = threading.Lock()
        # Forces both threads to actually overlap inside the critical
        # section instead of one finishing before the other starts.
        self.release = threading.Event()
        self.entered = threading.Event()

    def __call__(self, refresh_token):
        with self.lock:
            self.calls += 1
            first_caller = self.calls == 1
        if first_caller:
            self.entered.set()
            # Hold the broker call open until the second caller has had a
            # chance to reach this same function — if the lock fix works,
            # it never gets here at all while this is in flight.
            self.release.wait(timeout=5)
        if refresh_token in self.used:
            raise RuntimeError("invalid_grant: refresh token already used")
        self.used.add(refresh_token)
        new_access = f"access-{len(self.used)}"
        new_refresh = f"refresh-{len(self.used)}"
        return {"accessToken": new_access, "refreshToken": new_refresh,
                "expiresIn": 3600}


def _seed_connection(refresh_token):
    rec = {
        "userId": USER,
        "accessToken": user_store.encrypt_value("stale-access"),
        "refreshToken": user_store.encrypt_value(refresh_token),
        # Already expired, so BOTH threads decide a refresh is needed.
        "expiresAt": T0 - 10,
        "connectedAt": T0 - 100000,
        "selectedCtid": 111, "selectedMode": "demo",
        "accounts": [{"ctid": 111, "live": False}],
    }
    L._save_link(L._k_conn(USER), rec)


try:
    print("\n[1] two concurrent refreshes for the same user do not both "
          "hit the broker with the same refresh token")
    refresher = SingleUseRefresher("refresh-0")
    _seed_connection("refresh-0")

    results = {}
    errors = {}

    def call(name):
        try:
            results[name] = L.access_token_for(
                USER, now=T0, refresher=refresher, skew_s=120)
        except Exception as e:  # noqa: BLE001
            errors[name] = e

    t1 = threading.Thread(target=call, args=("first",))
    t1.start()
    refresher.entered.wait(timeout=5)
    t2 = threading.Thread(target=call, args=("second",))
    t2.start()
    # Give the second thread a real chance to reach the broker call before
    # releasing the first — this is the window the bug lived in.
    time.sleep(0.3)
    refresher.release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)

    check("the broker's refresh endpoint was called exactly once",
          refresher.calls == 1, f"called {refresher.calls} times")
    check("neither caller raised REFRESH_FAILED from the race",
          not errors, str(errors))
    check("both callers got a usable (non-empty) access token",
          bool(results.get("first")) and bool(results.get("second")),
          str(results))
    check("both callers agree on the SAME winning token "
          "(no lost-update split-brain)",
          results.get("first") == results.get("second"), str(results))

    rec = L._read_conn(USER)
    check("the stored record reflects the one successful refresh",
          user_store.decrypt_value(rec.get("accessToken"), fail_closed=True)
          == results.get("first"), "stored token does not match either result")

    print("\n[2] a genuinely unrecoverable refresh still raises "
          "(the fix does not mask a real failure)")
    _seed_connection("refresh-dead")

    def dead_refresher(token):
        raise RuntimeError("invalid_grant")

    try:
        L.access_token_for(USER, now=T0, refresher=dead_refresher, skew_s=120)
        check("a broker refusal raises REFRESH_FAILED", False, "did not raise")
    except L.LinkError as e:
        check("a broker refusal raises REFRESH_FAILED", e.code == "REFRESH_FAILED",
              e.code)

finally:
    shutil.rmtree(_TMP, ignore_errors=True)

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All concurrent cTrader token-refresh checks passed.")
