"""Unit tests for position_close.close_all_open — the backend half of
"Stop and close all": one close_demo call per currently-open position,
best-effort across positions, never raising for one position's failure."""
import os
import sys
import types

os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("APP_ENV", "dev")
os.environ.setdefault("PRODUCT", "forex")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from apex.platform import position_close as pc  # noqa: E402

_fails = []


def check(label, ok, detail=""):
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {label}" + (f" -> {detail}" if detail and not ok else ""))
    if not ok:
        _fails.append(label)


print("\n[1] close_all_open closes every open position, one call each")


def _fake_positions_two_open(user_id):
    return {"status": "ok", "accountId": "47765456",
            "data": [{"positionId": 1, "symbol": "EURUSD"},
                     {"positionId": 2, "symbol": "GBPUSD"}]}


calls = []


def _fake_close_demo(user_id, *, ctid, position_id, **kw):
    calls.append((ctid, position_id))
    return {"status": "FILLED", "sentence": "closed"}


import apex.platform.broker_read as _br  # noqa: E402
_orig_positions = _br.positions
_orig_close_demo = pc.close_demo
_br.positions = _fake_positions_two_open
pc.close_demo = _fake_close_demo
try:
    out = pc.close_all_open("u1")
    check("two positions closed", out["closedCount"] == 2, out)
    check("both calls used the right account id",
          all(c[0] == "47765456" for c in calls), calls)
    check("both position ids were attempted",
          {c[1] for c in calls} == {1, 2}, calls)
finally:
    _br.positions = _orig_positions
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
    _br.positions = _orig_positions
    pc.close_demo = _orig_close_demo

print("\n[3] no open positions -> empty, successful summary")


def _fake_positions_none(user_id):
    return {"status": "ok", "accountId": "47765456", "data": []}


_br.positions = _fake_positions_none
try:
    out = pc.close_all_open("u1")
    check("zero positions, zero closed/failed",
          out == {"results": [], "closedCount": 0, "failedCount": 0, "totalCount": 0}, out)
finally:
    _br.positions = _orig_positions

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
    _br.positions = _orig_positions

print(f"\n{'ALL PASSED' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
