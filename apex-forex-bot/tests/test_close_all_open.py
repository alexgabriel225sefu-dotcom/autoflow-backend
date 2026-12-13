"""Unit tests for position_close.close_all_open — the backend half of
"Stop and close all": one close_demo call per currently-open position,
best-effort across positions, never raising for one position's failure.

Section [0] drives the REAL broker_read.positions()/_read() code path
(a fake broker + connection, not a hand-rolled snapshot) specifically to
catch close_all_open reading the wrong response key — close_all_open used
to read snap["data"], but _read() always returns the row list under the
KEY IT WAS ASKED FOR ("positions" for a positions read), never "data".
That bug made every close-all sweep find zero rows and close nothing,
silently, while reporting a successful empty summary."""
import os
import sys
import types

os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("APP_ENV", "dev")
os.environ.setdefault("PRODUCT", "forex")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from apex.platform import position_close as pc  # noqa: E402
from apex.platform import broker_read as _br  # noqa: E402

_fails = []


def check(label, ok, detail=""):
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {label}" + (f" -> {detail}" if detail and not ok else ""))
    if not ok:
        _fails.append(label)


print("\n[0] the REAL broker_read.positions() shape — a regression guard "
      "for the wrong-key bug, not a hand-rolled fake")


class _RealBroker:
    def __init__(self, rows):
        self._rows = rows

    def get_all_positions(self):
        return self._rows

    def get_bid_ask(self, symbol):
        return 1.1000, 1.1002


def _conn_fn(uid, ctid=None):
    return {"ctid": "47765456", "mode": "demo", "accessToken": "SECRET-TOKEN"}


real_snap = _br.positions(
    "u1", connection_fn=_conn_fn,
    broker_fn=lambda: _RealBroker([{"positionId": 1, "symbol": "EURUSD", "side": "BUY"}]))
check("the real response carries the rows under 'positions', not 'data'",
      "positions" in real_snap and isinstance(real_snap["positions"], list), real_snap)
check("'data' is never the key a real positions read uses",
      "data" not in real_snap, real_snap)

calls = []


def _close_via_real_read(user_id, *, ctid, position_id, **kw):
    calls.append((ctid, position_id))
    return {"status": "FILLED", "sentence": "closed"}


_orig_br_positions = _br.positions
_orig_close_demo = pc.close_demo
_br.positions = lambda uid: _br._read(
    uid, "positions", lambda b: b.get_all_positions(), connection_fn=_conn_fn,
    broker_fn=lambda: _RealBroker([{"positionId": 9, "symbol": "EURUSD"}]))
pc.close_demo = _close_via_real_read
try:
    out = pc.close_all_open("u1")
    check("close_all_open finds and closes the position from a REAL _read() snapshot",
          out["closedCount"] == 1 and calls == [("47765456", 9)], (out, calls))
finally:
    _br.positions = _orig_br_positions
    pc.close_demo = _orig_close_demo

print("\n[1] close_all_open closes every open position, one call each")


def _fake_positions_two_open(user_id):
    return {"status": "ok", "accountId": "47765456",
            "positions": [{"positionId": 1, "symbol": "EURUSD"},
                          {"positionId": 2, "symbol": "GBPUSD"}]}


calls = []


def _fake_close_demo(user_id, *, ctid, position_id, **kw):
    calls.append((ctid, position_id))
    return {"status": "FILLED", "sentence": "closed"}


_br.positions = _fake_positions_two_open
pc.close_demo = _fake_close_demo
try:
    out = pc.close_all_open("u1")
    check("two positions closed", out["closedCount"] == 2, out)
    check("neither is pending", out["pendingCount"] == 0, out)
    check("both calls used the right account id",
          all(c[0] == "47765456" for c in calls), calls)
    check("both position ids were attempted",
          {c[1] for c in calls} == {1, 2}, calls)
finally:
    _br.positions = _orig_br_positions
    pc.close_demo = _orig_close_demo

print("\n[2] one position's failure does not stop the rest")


def _fake_close_demo_one_fails(user_id, *, ctid, position_id, **kw):
    if position_id == 1:
        raise pc.CloseRefused("CLOSE_REFUSED", "nope")
    return {"status": "FILLED", "sentence": "closed"}


_br.positions = _fake_positions_two_open
pc.close_demo = _fake_close_demo_one_fails
try:
    out = pc.close_all_open("u1")
    check("one closed, one failed", out["closedCount"] == 1 and out["failedCount"] == 1, out)
    check("the failed one is reported as ERROR with the refusal detail",
          any(r["positionId"] == 1 and r["status"] == "ERROR" and "nope" in r["sentence"]
              for r in out["results"]), out)
finally:
    _br.positions = _orig_br_positions
    pc.close_demo = _orig_close_demo

print("\n[3] no open positions -> empty, successful summary")


def _fake_positions_none(user_id):
    return {"status": "ok", "accountId": "47765456", "positions": []}


_br.positions = _fake_positions_none
try:
    out = pc.close_all_open("u1")
    check("zero positions, zero closed/pending/failed",
          out == {"results": [], "closedCount": 0, "pendingCount": 0,
                  "failedCount": 0, "totalCount": 0}, out)
finally:
    _br.positions = _orig_br_positions

print("\n[4] could not read positions at all -> raises CloseRefused, not a silent {}")


def _fake_positions_unreadable(user_id):
    return {"status": "error", "reason": "broker unavailable"}


_br.positions = _fake_positions_unreadable
try:
    try:
        pc.close_all_open("u1")
        check("raises when positions cannot be read", False)
    except pc.CloseRefused as e:
        check("raises when positions cannot be read", True)
        check("carries the real reason", "broker unavailable" in str(e), str(e))
finally:
    _br.positions = _orig_br_positions

print("\n[5] QUEUED (an MT5 close sent, not yet EA-confirmed) is pending, "
      "never counted as closed")


def _fake_close_demo_mixed(user_id, *, ctid, position_id, **kw):
    if position_id == 1:
        return {"status": "FILLED", "sentence": "closed"}
    return {"status": "QUEUED", "sentence": "waiting for the EA"}


_br.positions = _fake_positions_two_open
pc.close_demo = _fake_close_demo_mixed
try:
    out = pc.close_all_open("u1")
    check("one closed, one pending, none failed",
          out["closedCount"] == 1 and out["pendingCount"] == 1
          and out["failedCount"] == 0, out)
    check("the summary never claims a pending close is closed",
          out["closedCount"] != out["totalCount"], out)
finally:
    _br.positions = _orig_br_positions
    pc.close_demo = _orig_close_demo

print(f"\n{'ALL PASSED' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
