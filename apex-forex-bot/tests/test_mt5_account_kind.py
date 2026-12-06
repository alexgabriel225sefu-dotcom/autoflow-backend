"""account_kind.classify and multi_account.isolate with an MT5 bridge,
additive to the cTrader-only behaviour tests/test_account_kind.py and
tests/test_multi_account_isolation.py already cover.

Run: python3 tests/test_mt5_account_kind.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5kind-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
for v in ("A4T_LIVE_PILOT_PAIRS", "A4T_LIVE_PILOT_SYMBOLS", "A4T_LIVE_PILOT_MAX_UNITS"):
    os.environ.pop(v, None)

from apex.platform import account_kind as K          # noqa: E402
from apex.platform import multi_account as M          # noqa: E402

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(name if not detail else f"{name} — {detail}")
        print(f"  FAIL {name} {detail}")


def ct_status(accounts=(), live_allowed=False):
    return {"connected": bool(accounts), "accounts": list(accounts),
            "liveAllowed": live_allowed, "selected": None}


print("\n[1] a call with no mt5_status is byte-identical to the cTrader-only path")
acc = [{"ctid": 1, "mode": "demo", "label": "Demo"}]
before = K.classify("u1", ct_status(acc))
after = K.classify("u1", ct_status(acc), mt5_status=None)
check("identical output when mt5_status is omitted or None", before == after)
check("no 'mt5' row sneaks in uninvited",
      not any(r.get("broker") == "mt5" for r in after["accounts"]))

print("\n[2] an MT5 bridge with no cTrader link still shows up")
out = K.classify("u1", {"connected": False}, mt5_status={"linked": True, "connected": True})
check("connected becomes true because of the MT5 row alone", out["connected"] is True)
check("exactly one account, the MT5 one", len(out["accounts"]) == 1)
mt5_row = out["accounts"][0]
check("broker is mt5", mt5_row["broker"] == "mt5")
check("kind is unverified — the EA never reports demo/live",
      mt5_row["kind"] == "unverified")
check("unverified is closed to live orders", mt5_row["liveState"] == "not_enabled")
check("counted in the summary", out["summary"]["unverified"] == 1)

print("\n[3] MT5 adds to cTrader's own accounts rather than replacing them")
out2 = K.classify("u1", ct_status(acc), mt5_status={"linked": True, "connected": False})
check("both accounts present", len(out2["accounts"]) == 2)
check("the cTrader row is untouched",
      any(r.get("broker") == "ctrader" and r["ctid"] == 1 for r in out2["accounts"]))
check("the MT5 row reports its own (disconnected) wire state",
      any(r.get("broker") == "mt5" and r["connected"] is False
          for r in out2["accounts"]))
check("summary now counts the cTrader demo plus the MT5 unverified",
      out2["summary"] == {"demo": 1, "live": 0, "unverified": 1})

print("\n[4] an unlinked MT5 bridge adds nothing")
out3 = K.classify("u1", ct_status(acc), mt5_status={"linked": False, "connected": False})
check("only the cTrader account", len(out3["accounts"]) == 1)

print("\n[5] multi_account.isolate scopes an MT5 entry without a ctid")
iso = M.isolate("u1", [{"ctid": 1, "mode": "demo", "broker": "ctrader"},
                       {"broker": "mt5", "mode": None, "selected": True}])
check("two scoped rows", len(iso["accounts"]) == 2)
ct_row = next(r for r in iso["accounts"] if r["broker"] == "ctrader")
mt5_row2 = next(r for r in iso["accounts"] if r["broker"] == "mt5")
check("the cTrader scope is unchanged", ct_row["scope"] == "u1:1")
check("the MT5 scope is keyed by the broker name, not a ctid",
      mt5_row2["scope"] == "u1:mt5", mt5_row2["scope"])
check("MT5's selected flag is preserved", mt5_row2["selected"] is True)

print("\n[6] a broker-less, ctid-less row is still dropped — no silent invention")
iso2 = M.isolate("u1", [{"mode": "demo"}])
check("a row with neither ctid nor broker=mt5 is skipped",
      iso2["accounts"] == [])

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 account-kind/multi-account checks passed.")
