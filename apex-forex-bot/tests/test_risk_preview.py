"""Pre-Start risk preview: per-trade risk, worst-case exposure, the daily
loss cap and the estimated size — read-only, against the account's REAL
balance, before the client presses Start.

WHAT THESE TESTS WILL NOT ACCEPT

* An order placed, a position closed, or a rule stored — this is a read.
* The broker's generic class-based minimum presented as its own real
  number — `minLotSource` must say which one it is.
* A worst-case exposure or daily cap figure that silently disagrees with
  the SAME forex.* functions the engine itself enforces at order time.
* A demo preview silently pricing against a connected live account, or the
  reverse.
* Profit or performance language anywhere in the response.
* A malformed request reaching a broker at all.

Run: python3 tests/test_risk_preview.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-risk-preview-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        detail = str(detail) if detail else ""
        _fails.append(f"{name}{(' — ' + detail) if detail else ''}")
        print(f"  FAIL {name} {detail}")


from apex.platform import automation_setup as SETUP          # noqa: E402
from apex.platform import broker_read as BR                  # noqa: E402
from apex.platform import ratelimit as RL                    # noqa: E402

BODY = {
    "symbols": ["EURUSD"], "timeframe": "1h", "account": "demo",
    "riskPercent": 1, "maxDailyLossPercent": 4, "maxOpenPositions": 2,
    "stopSource": "default",
}


def bars(n=60, base=1.1000, rng=0.0012):
    out, px = [], base
    for i in range(n):
        out.append({"open": px, "high": px + rng / 2, "low": px - rng / 2,
                    "close": px + (0.0001 if i % 2 else -0.0001), "time": i})
        px = out[-1]["close"]
    return out


class _Broker:
    def __init__(self, boom=None, minimum=1000.0, few=False, no_min_units=False,
                base=1.1000, rng=0.0012, balance=10_000.0):
        self.boom, self.minimum, self.few, self.no_min_units = boom, minimum, few, no_min_units
        self.base, self.rng, self.balance = base, rng, balance

    def get_candles(self, sym, tf, n):
        if self.boom:
            raise self.boom
        return bars(5 if self.few else 60, base=self.base, rng=self.rng)

    def get_balance(self):
        return self.balance

    def min_units(self, sym):
        if self.no_min_units:
            raise RuntimeError("MT5 bridge: no SPEC= yet")
        return self.minimum


def conn_fn(mode="demo"):
    def f(uid, ctid=None):
        return {"ctid": "801", "mode": mode, "accessToken": "SECRET-TOKEN"}
    return f


print("\n[1] automation_setup._preview_validate: every required field, and "
      "none it does not need")
check("a complete body passes", SETUP._preview_validate(BODY) == [])
for field, bad in [("symbols", []), ("symbols", None), ("timeframe", "7h"),
                   ("account", "paper"), ("riskPercent", 0),
                   ("riskPercent", "x"), ("maxDailyLossPercent", 0),
                   ("maxOpenPositions", 0), ("maxOpenPositions", 1.5),
                   ("stopSource", "broker")]:
    bad_body = {**BODY, field: bad}
    problems = SETUP._preview_validate(bad_body)
    check(f"a bad {field} ({bad!r}) is refused",
          any(p.startswith(f"{field}:") for p in problems), problems)
check("stopLossPips is NOT required when the stop source is the default",
      SETUP._preview_validate({**BODY, "stopSource": "default"}) == [])
check("stopLossPips IS required when the client chose their own stop",
      any(p.startswith("stopLossPips:") for p in
          SETUP._preview_validate({**BODY, "stopSource": "client"})))
check("a client stop is accepted once given",
      SETUP._preview_validate(
          {**BODY, "stopSource": "client", "stopLossPips": 15}) == [])
check("capitalAllocated is optional — a preview with none still reads the "
      "whole real balance", "capitalAllocated" not in BODY
      and SETUP._preview_validate(BODY) == [])
check("a capitalAllocated within range is accepted",
      SETUP._preview_validate({**BODY, "capitalAllocated": 100}) == [])
check("a capitalAllocated of 0 is refused (below CAPITAL_MIN)",
      any(p.startswith("capitalAllocated:") for p in
          SETUP._preview_validate({**BODY, "capitalAllocated": 0})))
check("strategy/sourceRuleId are not asked for either — a preview is not a "
      "rule", "strategy" not in BODY and "sourceRuleId" not in BODY)

try:
    SETUP.risk_preview("u1", {**BODY, "account": "paper"})
    check("risk_preview() raises SetupInvalid on a bad body", False)
except SETUP.SetupInvalid as e:
    check("risk_preview() raises SetupInvalid on a bad body",
          any("account" in p for p in e.problems), e.problems)

print("\n[2] broker_read.risk_preview: the real numbers, against the real "
      "balance — ATR-based default stop")
ok = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=2,
    note=SETUP.RISK_PREVIEW_NOTE,
    connection_fn=conn_fn("demo"), broker_fn=lambda: _Broker())
check("the read answers ok", ok.get("status") == "ok", str(ok))
p = ok.get("riskPreview") or {}
check("balance is the broker's real one, not typed in", p.get("balance") == 10_000.0, p)
check("the target is 1% of that balance",
      abs(p.get("targetRiskUsd", 0) - 100.0) < 0.01, p)
check("minLotSource says 'broker' when the adapter answered",
      p.get("minLotSource") == "broker", p)
check("worst-case exposure is the per-trade risk times maxOpenPositions",
      abs(p.get("worstCaseExposureUsd", 0) - p.get("riskPerTradeUsd", 0) * 2) < 0.02, p)
check("the daily cap is 4% of the real balance (nothing has happened yet today)",
      abs(p.get("maxDailyLossUsd", 0) - 400.0) < 0.01, p)
check("it is explicitly an estimate, with a note",
      "estimate" in (p.get("note") or "").lower(), p)
check("the account and mode it was read for are carried",
      ok.get("accountId") == "801" and ok.get("mode") == "demo")

e2e = SETUP.risk_preview("u1", BODY, connection_fn=conn_fn("demo"),
                         broker_fn=lambda: _Broker())
check("end to end through automation_setup.risk_preview: still ok",
      e2e.get("status") == "ok", e2e)
check("...and the note is the module's own RISK_PREVIEW_NOTE, not empty",
      e2e["riskPreview"]["note"] == SETUP.RISK_PREVIEW_NOTE)

print("\n[3] the client's own stop is used verbatim when stopSource is "
      "'client', not re-derived from ATR")
ok2 = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=1,
    stop_source="client", stop_loss_pips=15,
    connection_fn=conn_fn("demo"), broker_fn=lambda: _Broker())
check("the stated stop is exactly the client's own",
      ok2["riskPreview"]["stopLossPips"] == 15.0, ok2)
check("stopSource is echoed back", ok2["riskPreview"]["stopSource"] == "client")

# Use the actual cTrader volume calculation with offline symbol metadata.
from apex.brokers.ctrader import CtraderBroker


class SteppedBroker(_Broker):
    order_units = CtraderBroker.order_units
    _order_volume = CtraderBroker._order_volume
    min_units = CtraderBroker.min_units

    def _symbol_id(self, symbol):
        return 7

    def _vol_rules(self, sid):
        return 75_000, 75_000


stepped = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=1,
    stop_source="client", stop_loss_pips=15,
    capital_allocated=10_000, connection_fn=conn_fn("demo"),
    broker_fn=lambda: SteppedBroker(balance=20_000))["riskPreview"]
check("preview uses the broker minimum even below the generic FX floor",
      stepped["minUnits"] == 750, stepped)
check("preview prices the same rounded-down size as the wire",
      stepped["units"] == 66000 and stepped["riskPerTradeUsd"] == 99, stepped)

print("\n[4] the broker's own minimum is disclosed as an estimate when it "
      "cannot be read, never silently presented as the broker's own number")
est = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=1,
    connection_fn=conn_fn("demo"), broker_fn=lambda: _Broker(no_min_units=True))
check("minLotSource is 'estimate' when the broker could not answer",
      est["riskPreview"]["minLotSource"] == "estimate", est)

print("\n[5] a trade whose broker minimum forces a bigger size than the "
      "target discloses it, rather than silently sizing past the client's "
      "own risk choice")
gold = BR.risk_preview(
    "u1", symbol="XAUUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=1,
    connection_fn=conn_fn("demo"),
    broker_fn=lambda: _Broker(minimum=1.0, base=4040.0, rng=40.0, balance=3817.21))
gp = gold["riskPreview"]
check("the minimum-size trade risks noticeably more than the 1% target",
      gp["riskPerTradeUsd"] > gp["targetRiskUsd"] * 1.5, gp)
check("and that is flagged", gp["minLotExceedsTarget"] is True, gp)

print("\n[6] the worst-case exceeding the daily cap is flagged, not buried")
# A single trade can't exceed a 4%-of-balance cap on its own at 1% risk, so
# force it with a tiny cap and several allowed positions.
capped = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=0.5, max_open_positions=8,
    connection_fn=conn_fn("demo"), broker_fn=lambda: _Broker())
cp = capped["riskPreview"]
check("eight 1%-risk positions exceed a 0.5% daily cap",
      cp["worstCaseExceedsDailyCap"] is True, cp)
not_capped = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=50, max_open_positions=1,
    connection_fn=conn_fn("demo"), broker_fn=lambda: _Broker())
check("a generous cap with one position is not flagged",
      not_capped["riskPreview"]["worstCaseExceedsDailyCap"] is False)

print("\n[7] demo/live binding — never prices a demo preview against a "
      "connected LIVE account, or the reverse")
mismatched = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=1,
    connection_fn=conn_fn("live"), broker_fn=lambda: _Broker())
check("a live-only connection answering a demo preview is refused as a "
      "mismatch, not served", mismatched.get("status") != "ok", mismatched)
check("and carries no risk numbers", "riskPreview" not in mismatched, mismatched)

print("\n[8] it will not guess")
few = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=1,
    connection_fn=conn_fn("demo"), broker_fn=lambda: _Broker(few=True))
check("too few bars to estimate the default stop is unavailable, not a "
      "made-up number", few.get("status") == "unavailable" and "riskPreview" not in few, few)
boom = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=1,
    connection_fn=conn_fn("demo"),
    broker_fn=lambda: _Broker(boom=RuntimeError("connect failed SECRET-TOKEN")))
check("a broker that cannot answer is `unavailable`, with no data key",
      boom.get("status") == "unavailable" and "riskPreview" not in boom, boom)
check("and the reason carries no token", "SECRET-TOKEN" not in str(boom), str(boom))
for label, kw in [
    ("an unknown stop_source", dict(stop_source="broker")),
    ("a client stop_source with no stop_loss_pips", dict(stop_source="client")),
    ("a client stop_source with a non-positive stop", dict(stop_source="client", stop_loss_pips=0)),
]:
    try:
        BR.risk_preview("u1", symbol="EURUSD", timeframe="1h", account="demo",
                        risk_percent=1, max_daily_loss_percent=4,
                        max_open_positions=1, connection_fn=conn_fn("demo"),
                        broker_fn=lambda: _Broker(), **kw)
        check(f"{label} is refused", False, "no ValueError")
    except ValueError:
        check(f"{label} is refused", True)

print("\n[9] it is a read, wired like one, and never places an order or "
      "closes a position")
check("`automation/setup/risk-preview` is an ordinary read until a broker "
      "is known to be linked",
      RL.classify("GET", "automation/setup/risk-preview") == "default",
      RL.classify("GET", "automation/setup/risk-preview"))
api_src = open(os.path.join(ROOT, "apex", "platform", "api.py"), encoding="utf-8").read()
check("the route exists", '"setup/risk-preview"' in api_src)
block = api_src[api_src.index('action == "setup/risk-preview"'):][:2400]
check("and is metered with the other broker market-data reads",
      "_spend_broker_read(p.user_id)" in block, block)
check("the route authenticates before it reads", "_authenticate(headers)" in block)
check("a malformed request answers SETUP_INVALID with the problems list",
      "SETUP_INVALID" in block and "e.problems" in block, block)
br_src = open(os.path.join(ROOT, "apex", "platform", "broker_read.py"), encoding="utf-8").read()
fn = br_src[br_src.index("def risk_preview"):br_src.index("def _shape")]
for banned in ("place_order", "close_position", "amend_sltp", "force_trade",
               "authorize_order", "bridge", "live_execution", "_store.create",
               "_store.activate", "_auto.start"):
    check(f"the preview names no `{banned}`", banned not in fn)
setup_src = open(os.path.join(ROOT, "apex", "platform", "automation_setup.py"),
                 encoding="utf-8").read()
risk_preview_fn = setup_src[setup_src.index("def risk_preview(user_id, body"):
                                           setup_src.index("def submit(")]
for banned in ("_store.create", "_store.activate", "_auto.start", "place_order"):
    check(f"automation_setup.risk_preview names no `{banned}` either",
          banned not in risk_preview_fn)

print("\n[11] capitalAllocated caps the sizing basis at "
      "min(capitalAllocated, balance) — the account's balance alone is "
      "never the whole story once the client said how much of it is this "
      "automation's to use")
small = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=0.25, max_daily_loss_percent=0.5, max_open_positions=1,
    capital_allocated=100, connection_fn=conn_fn("demo"),
    broker_fn=lambda: _Broker(balance=4270.68))
sp = small["riskPreview"]
check("balance is still the REAL balance, disclosed honestly",
      sp["balance"] == 4270.68, sp)
check("but sizing basis is capped at the capital allocated, not the balance",
      sp["sizingBasis"] == 100.0, sp)
check("capitalAllocated is echoed back",
      sp["capitalAllocated"] == 100.0, sp)
check("the per-trade target is 0.25% of the $100 cap ($0.25), not of the "
      "$4,270.68 balance", abs(sp["targetRiskUsd"] - 0.25) < 0.01, sp)
check("the daily cap is 0.5% of the $100 cap ($0.50), not of the balance",
      abs(sp["maxDailyLossUsd"] - 0.50) < 0.01, sp)

uncapped = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=1,
    capital_allocated=50_000, connection_fn=conn_fn("demo"),
    broker_fn=lambda: _Broker(balance=10_000.0))
up = uncapped["riskPreview"]
check("a capital allocated ABOVE the real balance never inflates sizing — "
      "the basis stays the balance", up["sizingBasis"] == 10_000.0, up)
check("capitalAllocated is still echoed, even though it did not bind",
      up["capitalAllocated"] == 50_000.0, up)

no_cap = BR.risk_preview(
    "u1", symbol="EURUSD", timeframe="1h", account="demo",
    risk_percent=1, max_daily_loss_percent=4, max_open_positions=1,
    connection_fn=conn_fn("demo"), broker_fn=lambda: _Broker())
check("omitting capitalAllocated keeps the old behavior exactly — sizing "
      "basis is the whole balance and capitalAllocated reads null",
      no_cap["riskPreview"]["sizingBasis"] == no_cap["riskPreview"]["balance"]
      and no_cap["riskPreview"]["capitalAllocated"] is None, no_cap)

e2e_capped = SETUP.risk_preview(
    "u1", {**BODY, "capitalAllocated": 100}, connection_fn=conn_fn("demo"),
    broker_fn=lambda: _Broker(balance=4270.68))
check("end to end through automation_setup.risk_preview, the cap reaches "
      "the broker read", e2e_capped["riskPreview"]["sizingBasis"] == 100.0,
      e2e_capped)

print("\n[10] neutral wording — no profit or performance claims anywhere "
      "in the preview's own text")
for text in (ok["riskPreview"]["note"], SETUP.RISK_PREVIEW_NOTE):
    low = text.lower()
    for banned in ("profit", "win rate", "successful", "guaranteed"):
        check(f"{text[:30]!r}... has no {banned!r}", banned not in low)
check("it explicitly says it never places an order",
      "order" in SETUP.RISK_PREVIEW_NOTE.lower())
check("it explicitly says these are estimates",
      "estimate" in SETUP.RISK_PREVIEW_NOTE.lower())

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All risk-preview checks passed.")
