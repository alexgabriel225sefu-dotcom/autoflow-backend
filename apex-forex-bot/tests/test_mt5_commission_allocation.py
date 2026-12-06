"""The P2 from Codex's review of PR #6 at `0a24d59`: "Opening commission is
added to each partial close and then summed by position ID, duplicating
commission (ApexBridge.mq5:247-264; mt5_bridge.py:728-733)."

The bridge server's own aggregation (_merge_mt5_close_row) was always
correct — it just SUMS whatever commission each DEAL= line reports, which is
the right thing to do once a position closes in several tranches. The bug
was entirely on the EA side: BuildDealHistory added the FULL opening
commission to EVERY tranche's row instead of each tranche's own share, so
summing them back together counted it once per tranche.

This cannot run the fixed EA (no MQL5 toolchain here — see ApexBridge.mq5's
own 2.13 version note for the actual fix: each tranche's row now carries
`openingCommission * (tranche_lots / opening_lots)`). What it CAN prove is
the server-side half of the contract: given the lines a correctly-fixed EA
is specified to send, the merge reconstructs the single real commission —
not a multiple of it — regardless of how many tranches a position closed
in or how uneven their sizes were.

Run: python3 tests/test_mt5_commission_allocation.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5comm-")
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


class MemStore:
    def __init__(self):
        self.kv = {}
        self.users = {}

    def install(self):
        import apex.user_store as us
        self.saved = {n: getattr(us, n) for n in (
            "load", "update", "get_blob_strict", "set_blob", "del_blob",
            "_eval", "_USE_REDIS", "claim_value", "release_claim")}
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

        self.transition_claims = {}
        us.claim_value = claim
        us.release_claim = release
        us.load = lambda uid: dict(self.users.get(str(uid), {}))
        us.update = (lambda uid, patch, **k:
                    self.users.setdefault(str(uid), {}).update(patch) or True)
        us.get_blob_strict = lambda k: self.kv.get(k)
        us.set_blob = lambda k, v, ttl_s=None: self.kv.__setitem__(k, v) or True
        us.del_blob = lambda k: (1 if self.kv.pop(k, None) is not None else 0)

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

from apex.brokers import mt5_bridge as mb  # noqa: E402

USER = "comm-user"

try:
    tok = mb.generate_secret(USER)
    bc = mb.MT5Broker(__import__("types").SimpleNamespace(USER_ID=USER))

    print("\n1. a position closed in two EVEN tranches: the real commission "
          "— $5 on a 1.00-lot open — is split 50/50 by a correctly-fixed EA, "
          "and the merge reconstructs exactly $5, not $10")
    # Opened 1.00 lot, $5 commission on the opening deal. Closed in two
    # 0.50-lot tranches. A 2.13+ EA allocates 5 * (0.50/1.00) = 2.50 to each.
    body = (f"SECRET={tok}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSYMBOL=EURUSD\nBID=1.0850\nASK=1.0852\n"
            f"BALANCE=10000\nEQUITY=10000\nPOSITION=NONE\n"
            f"DEAL=701|EURUSD|BUY|0.50|1.08000|1.08300|10.00|1700000000|1700001000|0|2.50\n"
            f"DEAL=701|EURUSD|BUY|0.50|1.08000|1.08500|20.00|1700000000|1700002000|0|2.50\n")
    mb.handle_sync(body)
    hist = bc.get_deal_history(0, 2_000_000_000)
    row = hist["deals"]["701"]
    check("exactly one merged row", len(hist["deals"]) == 1, hist["deals"])
    check("the allocated shares sum to the ONE real commission ($5), not "
          "$10 (what adding the full $5 to each tranche would have given)",
          abs(row["commissionUsd"] - 5.00) < 1e-9, row)
    check("gross P&L is still the sum of both tranches",
          abs(row["grossPnl"] - 30.00) < 1e-9, row)

    print("\n2. UNEVEN tranches (0.20 + 0.80 of a 1.00-lot open, $10 "
          "commission): still reconstructs the one real total, "
          "proportional allocation handling an uneven split correctly")
    tok2 = mb.generate_secret("comm-user-2")
    bc2 = mb.MT5Broker(__import__("types").SimpleNamespace(USER_ID="comm-user-2"))
    # 0.20/1.00 * 10 = 2.00 ; 0.80/1.00 * 10 = 8.00
    body2 = (f"SECRET={tok2}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSYMBOL=EURUSD\nBID=1.0850\nASK=1.0852\n"
             f"BALANCE=10000\nEQUITY=10000\nPOSITION=NONE\n"
             f"DEAL=901|EURUSD|BUY|0.20|1.08000|1.08300|4.00|1700000000|1700001000|0|2.00\n"
             f"DEAL=901|EURUSD|BUY|0.80|1.08000|1.08500|16.00|1700000000|1700002000|0|8.00\n")
    mb.handle_sync(body2)
    hist2 = bc2.get_deal_history(0, 2_000_000_000)
    row2 = hist2["deals"]["901"]
    check("still reconstructs the single real $10 commission",
          abs(row2["commissionUsd"] - 10.00) < 1e-9, row2)

    print("\n3. a position closed in ONE tranche (the common case) is "
          "completely unaffected — the allocated share IS the whole thing")
    tok3 = mb.generate_secret("comm-user-3")
    bc3 = mb.MT5Broker(__import__("types").SimpleNamespace(USER_ID="comm-user-3"))
    body3 = (f"SECRET={tok3}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSYMBOL=EURUSD\nBID=1.0850\nASK=1.0852\n"
             f"BALANCE=10000\nEQUITY=10000\nPOSITION=NONE\n"
             f"DEAL=555|EURUSD|BUY|1.00|1.08000|1.08500|50.00|1700000000|1700002000|0|5.00\n")
    mb.handle_sync(body3)
    hist3 = bc3.get_deal_history(0, 2_000_000_000)
    row3 = hist3["deals"]["555"]
    check("a single-tranche close reports the commission unchanged",
          abs(row3["commissionUsd"] - 5.00) < 1e-9, row3)

finally:
    store.restore()

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 commission-allocation checks passed.")
