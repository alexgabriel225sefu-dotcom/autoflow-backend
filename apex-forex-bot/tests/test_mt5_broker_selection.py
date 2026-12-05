"""user_loop._make_broker chooses MT5 only when an account has connected it,
and every other account is bit-for-bit unaffected.

Run: python3 tests/test_mt5_broker_selection.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5sel-")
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


import apex.user_loop as UL                      # noqa: E402
from apex.brokers.mt5_bridge import MT5Broker    # noqa: E402
from apex.brokers.ctrader import CtraderBroker    # noqa: E402

print("\n[1] no broker_kind at all -> cTrader, exactly as before")
broker, cfg = UL._make_broker({"paper": True}, "user-plain")
check("an account with no broker_kind key gets a CtraderBroker",
      isinstance(broker, CtraderBroker), type(broker))

print("\n[2] broker_kind explicitly 'ctrader' -> cTrader")
broker, cfg = UL._make_broker({"paper": True, "broker_kind": "ctrader"}, "user-ct")
check("an explicit 'ctrader' still gets a CtraderBroker",
      isinstance(broker, CtraderBroker), type(broker))

print("\n[3] broker_kind 'mt5' -> MT5Broker, same cfg shape")
broker, cfg = UL._make_broker(
    {"paper": False, "broker_kind": "mt5", "risk": 0.02, "sl_pips": 25,
     "symbol": "EURUSD"}, "user-mt5")
check("an 'mt5' account gets an MT5Broker", isinstance(broker, MT5Broker), type(broker))
check("the broker-agnostic settings are still on cfg",
      cfg.RISK_PER_TRADE == 0.02 and cfg.STOP_LOSS_PIPS == 25, (cfg.RISK_PER_TRADE, cfg.STOP_LOSS_PIPS))
check("the broker knows which user it belongs to",
      broker.user_id == "user-mt5", broker.user_id)

print("\n[4] 'mt5' with no user_id is refused, not built anonymously")
try:
    UL._make_broker({"broker_kind": "mt5"})
    check("MT5 with no user_id raises", False, "it built one")
except ValueError:
    check("MT5 with no user_id raises", True)

print("\n[5] an unrecognised broker_kind falls back to cTrader rather than crashing")
broker, cfg = UL._make_broker({"paper": True, "broker_kind": "oanda"}, "user-weird")
check("an unknown broker_kind is treated as cTrader (the existing allowlist, "
      "unchanged)", isinstance(broker, CtraderBroker), type(broker))

print("\n[6] an explicit ctid is never served by MT5, even on an MT5-active "
      "account that still has a cTrader account connected too — the review "
      "finding: broker_read asks for a REAL ctid, the factory used to hand "
      "back MT5Broker anyway because it only read broker_kind")
broker, cfg = UL._make_broker(
    {"paper": False, "broker_kind": "mt5"}, "user-dual", ctid=987654)
check("a real ctid forces the cTrader branch regardless of broker_kind",
      isinstance(broker, CtraderBroker), type(broker))
check("and with no ctid at all, the same account still gets MT5",
      isinstance(UL._make_broker(
          {"paper": False, "broker_kind": "mt5"}, "user-dual")[0], MT5Broker))

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 broker-selection checks passed.")
