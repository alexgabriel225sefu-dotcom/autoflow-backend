"""automation._preflight refuses to start on an MT5-active account, rather
than starting a loop that then fails on every tick because MT5Broker has no
get_open_position()/leverage_for() — one of Codex's P1s on PR #6's review of
`0a24d59`: "preflight requires cTrader; after that, the loop calls
broker.get_open_position(), which MT5Broker does not implement... add the
complete MT5 broker contract or refuse at activation with a clear, tested
reason." This is the refusal half of that choice.

Isolates exactly the new check: every other `_preflight` dependency
(emergency, entitlement, the rule store) is monkeypatched to a known-good
answer, so a regression in the MT5 check cannot hide behind one of those.

Run: python3 tests/test_mt5_automation_refused.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5autoref-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(name if not detail else f"{name} — {detail}")
        print(f"  FAIL {name} {detail}")


from apex.platform import automation as auto               # noqa: E402
from apex.platform import ruledoc as rd                      # noqa: E402

USER = "mt5-auto-refused"
RULE_ID = "rule-1"

# Neutralize every OTHER preflight dependency so only the new MT5 check is
# exercised. A real emergency/entitlement/store failure would also raise
# AutomationRefused-shaped exceptions, which would make this test pass for
# the wrong reason.
auto._emerg.check = lambda **k: None
auto._ent.require_activation = lambda uid: None
auto._store.get = lambda owner_id, rule_doc_id: {"state": rd.ACTIVE}

_ctrader_connection_calls = []


def _tripwire(user_id):
    _ctrader_connection_calls.append(user_id)
    return None  # would normally raise NO_ACCOUNT


auto._link.get_ctrader_connection = _tripwire

try:
    print("\n[1] an MT5-active account is refused before the cTrader checks "
          "even run")
    auto._mt5_link.broker_kind = lambda uid: "mt5"
    try:
        auto._preflight(USER, RULE_ID)
        check("MT5-active account refused to start automation", False)
    except auto.AutomationRefused as e:
        check("raises AutomationRefused", True)
        check("with the dedicated MT5 code, not NO_ACCOUNT or something else",
              e.code == "MT5_AUTOMATION_UNAVAILABLE", e.code)
    check("the cTrader connection was never even read — the MT5 check runs "
          "first",
          _ctrader_connection_calls == [], _ctrader_connection_calls)

    print("\n[2] a cTrader (default) account is completely unaffected — "
          "still reaches the NO_ACCOUNT refusal exactly as before")
    auto._mt5_link.broker_kind = lambda uid: "ctrader"
    try:
        auto._preflight(USER, RULE_ID)
        check("falls through to the cTrader NO_ACCOUNT refusal", False)
    except auto.AutomationRefused as e:
        check("raises AutomationRefused for the pre-existing reason",
              e.code == "NO_ACCOUNT", e.code)
    check("and THIS time the cTrader connection was actually read",
          _ctrader_connection_calls == [USER], _ctrader_connection_calls)

finally:
    pass

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5-automation-refusal checks passed.")
