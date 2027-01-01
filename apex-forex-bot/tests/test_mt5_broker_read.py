"""apex.platform.broker_read reading an MT5 account — positions, orders,
deals, balance, candles, symbols — through the real per-user bridge
(apex.brokers.mt5_bridge), not a test double. Proves the read surfaces that
make up Positions, Closed trades, Performance and Risk map actually reach
an MT5 account, the way they already reach a cTrader one.

Run: python3 tests/test_mt5_broker_read.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5read-")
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

from apex.platform import broker_read as R      # noqa: E402
from apex.platform import mt5_link as _mt5link  # noqa: E402
from apex.brokers import mt5_bridge as mb        # noqa: E402

USER = "mt5-reader"

try:
    print("\n[1] before connecting, every read says not connected — not an error")
    out = R.positions(USER)
    check("positions: not connected", out == {"connected": False, "status": R.NOT_CONNECTED,
                                               "reason": "no cTrader account is connected, "
                                                         "or none has been selected"},
          out)

    print("\n[2] connecting alone never routes reads through MT5")
    secret = _mt5link.connect(USER)["secret"]
    out = R.positions(USER)
    check("still the cTrader refusal — connect() only links, it does not "
          "activate (see the Phase 3 review this closes)",
          out.get("status") == R.NOT_CONNECTED and out.get("accountId") != "mt5",
          out)

    print("\n[3] the EA syncs: a position, candles, a closed trade, a mode")
    closed_at = int(time.time()) - 3600
    opened_at = closed_at - 3600
    body = (f"SECRET={secret}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.10000\nASK=1.10020\n"
            f"BALANCE=5000.00\nEQUITY=5010.00\nMODE=DEMO\n"
            f"POSITION=777|BUY|0.50|1.09500|1.09000|1.11000\n"
            f"DEAL=901|EURUSD|SELL|0.20|1.08000|1.08600|120.00|{opened_at}|{closed_at}|-0.40|-0.80\n")
    for i in range(60):
        c = 1.10 + i * 0.0001
        body += (f"CANDLE={1718000000 + i * 300}|{c:.5f}|{c + 0.0005:.5f}|"
                f"{c - 0.0005:.5f}|{c + 0.0002:.5f}|120\n")
    status, resp = mb.handle_sync(body)
    check("sync accepted", status == 200 and resp.startswith("OK"), (status, resp))

    print("\n[3b] activating makes MT5 this user's broker, now that a mode is known")
    activated = _mt5link.activate(USER)
    check("activation reports the mode back", activated.get("mode") == "demo", activated)
    out = R.positions(USER)
    check("still unavailable-not-crashed if read right after activation would "
          "race a stale bridge — but this one just synced, so it must work",
          out.get("status") == "ok", out)

    print("\n[4] positions() enriches the MT5 row the same way it enriches cTrader's")
    out = R.positions(USER)
    check("status ok", out.get("status") == "ok", out)
    rows = out.get("positions")
    check("exactly one position", isinstance(rows, list) and len(rows) == 1, rows)
    row = rows[0]
    check("symbol", row["symbol"] == "EUR_USD", row.get("symbol"))
    check("positionId is the EA's ticket", row["positionId"] == "777", row.get("positionId"))
    check("hasStop is true — the EA reported one", row["hasStop"] is True)
    check("stopDistancePips is computed, not null", row.get("stopDistancePips") is not None, row)
    check("riskToStop is computed from entry/stop/units", row.get("riskToStop") is not None, row)

    print("\n[4b] once activated, a bridge that stops syncing reads as unavailable")
    real_last_sync = mb._by_user[USER]["last_sync"]
    mb._by_user[USER]["last_sync"] = 0.0
    out = R.positions(USER)
    check("unavailable, not a crash — the EA is activated but offline",
          out.get("status") == R.UNAVAILABLE and out.get("accountId") == "mt5", out)
    mb._by_user[USER]["last_sync"] = real_last_sync

    print("\n[5] orders() is honestly always empty for MT5")
    out = R.orders(USER)
    check("status ok, empty list — not unavailable, mode is the EA's real "
          "demo/live/contest (bug fix: used to be hardcoded None)",
          out == {"connected": True, "status": "ok",
                   "accountId": "mt5", "mode": "demo",
                   "orders": []}, out)

    print("\n[6] account() reads the balance the EA reported")
    out = R.account(USER)
    check("balance", out.get("balance") == 5000.00, out)

    print("\n[7] candles() reads the EA's live window")
    out = R.candles(USER, symbol="EUR_USD", timeframe="5m", limit=10)
    check("status ok", out.get("status") == "ok", out)
    check("count matches what was asked for", out.get("count") == 10, out)

    print("\n[8] symbols() reports the one chart the EA is actually attached to")
    out = R.symbols(USER)
    check("status ok", out.get("status") == "ok", out)
    syms = out.get("symbols")
    check("the EA's own symbol is in the list", isinstance(syms, list) and len(syms) == 1, syms)

    print("\n[9] deals() reaches the EA's closed-trade report through the shared cache path")
    out = R.deals(USER, days=30)
    check("status ok", out.get("status") == "ok", out)
    deal_rows = out.get("deals")
    check("exactly one closed trade", isinstance(deal_rows, list) and len(deal_rows) == 1, deal_rows)
    d = deal_rows[0]
    check("symbol", d["symbol"] == "EURUSD", d)
    check("net combines the EA's net + swap + commission",
          abs(d["net"] - (120.00 - 0.40 - 0.80)) < 1e-9, d)
    check("positionId ties it back to the position", d["positionId"] == "901", d)

    print("\n[10] a user who explicitly stayed on cTrader is never routed to MT5")
    import apex.user_store as us
    us.update("ctrader-user", {"broker_kind": "ctrader"})
    out = R.positions("ctrader-user")
    check("a cTrader user with nothing linked gets the cTrader refusal, not MT5's",
          out.get("status") == R.NOT_CONNECTED and out.get("accountId") != "mt5", out)

    print("\n[10b] a DUAL-broker client (MT5 active, a cTrader account still "
          "connected too) asking for that cTrader account BY CTID never gets "
          "MT5 data back — the review finding: user_loop._make_broker ignored "
          "ctid and handed back an MT5Broker, which has no _ctid() for "
          "broker_read's own account-binding check to catch")
    us.update(USER, {"broker_kind": "mt5"})  # USER is still MT5-linked from [2]/[3]

    def fake_ctrader_connection(uid, *, ctid, purpose=None):
        check("the cTrader connection getter is asked for the right account",
              str(ctid) == "555", ctid)
        return {"ctid": 555, "mode": "demo", "accessToken": "tok-555"}

    out = R.positions(USER, ctid=555, connection_fn=fake_ctrader_connection)
    check("not the mt5 sentinel account id",
          out.get("accountId") != "mt5", out)
    check("not the EA's real synced position (ticket 777, EUR_USD) — "
          "that would mean MT5Broker served this cTrader-ctid request",
          not any(p.get("positionId") == "777"
                  for p in (out.get("positions") or [])), out)

    print("\n[11] disconnecting MT5 falls back to cTrader's own (empty) answer")
    _mt5link.disconnect(USER)
    out = R.positions(USER)
    check("no longer mt5", out.get("accountId") != "mt5", out)
    check("reads as not connected, like any client with nothing linked",
          out.get("status") == R.NOT_CONNECTED, out)

finally:
    store.restore()

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 broker-read checks passed.")
