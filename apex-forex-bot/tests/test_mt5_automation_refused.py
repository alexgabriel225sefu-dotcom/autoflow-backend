"""automation._preflight's MT5 path: a verified DEMO MT5 account starts
automation like any cTrader demo account always has, now that MT5Broker has
the contract the loop actually calls (get_open_position/leverage_for, bound
commands) — see test_mt5_command_binding.py for that half. A LIVE or
unverified MT5 account is refused, through entitlement.account_mode (also
fixed to recognize MT5 — see that module) rather than a bespoke MT5-only
check, so it is held to the exact same global release switch every live
cTrader account already is.

This used to assert the opposite — that automation refused to start on ANY
MT5 account at all, demo included, because MT5Broker lacked the methods the
loop calls on every tick. That refusal closed a real gap (Codex's P1 review
of PR #6: "preflight requires cTrader; after that, the loop calls
broker.get_open_position(), which MT5Broker does not implement... add the
complete MT5 broker contract or refuse at activation"). Once the contract
existed, the owner's own instruction was that MT5 automation has to be
functional, not permanently disabled — so this file now proves the
"implement" half of that choice instead of the "refuse" half.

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
for _banned in ("A4T_LIVE_EXECUTION", "APEX_ALLOW_LIVE_ACCOUNTS"):
    os.environ.pop(_banned, None)

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(name if not detail else f"{name} — {detail}")
        print(f"  FAIL {name} {detail}")


from apex.platform import automation as auto               # noqa: E402
from apex.platform import entitlement as ent                # noqa: E402
from apex.platform import licence as lic                     # noqa: E402
from apex.platform import plans as plans_mod                 # noqa: E402
from apex.platform import ruledoc as rd                       # noqa: E402
from apex.brokers import mt5_bridge as mb                     # noqa: E402

USER = "mt5-auto-refused"
RULE_ID = "rule-1"

auto._emerg.check = lambda **k: None
auto._store.get = lambda owner_id, rule_doc_id: {
    "state": rd.ACTIVE, "symbols": ["EUR_USD"]}

_ctrader_connection_calls = []


def _tripwire(user_id):
    _ctrader_connection_calls.append(user_id)
    return None


auto._link.get_ctrader_connection = _tripwire
auto._mt5_link.broker_kind = lambda uid: "mt5"

try:
    print("\n[1] a verified MT5 DEMO account with an active trial starts "
          "automation — the cTrader-specific path is never touched")
    plans_mod.start_trial(USER)
    mb.account_mode = lambda uid: "demo"
    mb.demo_login = lambda uid: "123456"
    auto.user_store.update(USER, {"mt5_active_login": "123456"})
    rule, conn = auto._preflight(USER, RULE_ID)
    check("rule is handed back unchanged", rule.get("state") == rd.ACTIVE, rule)
    check("conn reports the MT5-verified mode",
          conn == {"mode": "demo", "ctid": "123456", "provider": "mt5"}, conn)
    check("the cTrader connection getter was never read",
          _ctrader_connection_calls == [], _ctrader_connection_calls)

    print("\n[2] an MT5 account whose EA has never reported a mode is "
          "refused, not defaulted to demo — caught by entitlement's own "
          "account_mode (now MT5-aware), the same place a cTrader account "
          "with no confirmed mode is refused")
    mb.account_mode = lambda uid: None
    check("entitlement.account_mode reports unknown, never demo, for an "
          "unreported MT5 mode",
          ent.account_mode(USER) == ent.UNKNOWN, ent.account_mode(USER))
    try:
        auto._preflight(USER, RULE_ID)
        check("an unverified MT5 mode is refused", False)
    except ent.NotEntitled as e:
        check("refused as not connected/confirmed, same as cTrader's own "
              "unconfirmed-mode case",
              e.code == "NOT_CONNECTED", e.code)

    print("\n[3] a LIVE MT5 account is refused by the SAME global release "
          "switch every live cTrader account is refused by — no MT5-only "
          "live check needed, because entitlement.account_mode now "
          "recognizes MT5 at all")
    lic.grant(USER, plan=plans_mod.FOUNDER_LIVE, expires_at=None)
    mb.account_mode = lambda uid: "live"
    check("account_mode itself reports 'live' for this MT5 account",
          ent.account_mode(USER) == ent.LIVE, ent.account_mode(USER))
    check("the release switch is closed, same default as everywhere else",
          ent.live_execution_enabled() is False)
    try:
        auto._preflight(USER, RULE_ID)
        check("a live MT5 start is refused", False)
    except ent.NotEntitled as e:
        check("refused with the same reason a live cTrader account gets "
              "while the switch is closed",
              e.code == "LIVE_NOT_AVAILABLE", e.code)

    print("\n[4] a cTrader (default) account is completely unaffected — "
          "still reaches the NO_ACCOUNT refusal exactly as before")
    auto._mt5_link.broker_kind = lambda uid: "ctrader"
    _ctrader_connection_calls.clear()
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
print("All MT5-automation checks passed.")
