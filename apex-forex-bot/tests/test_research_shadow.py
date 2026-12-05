"""Shadow logger: frozen means frozen, nothing is selected without a candidate, no orders."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from research import shadow  # noqa: E402

fails = []


def check(name, cond):
    print(("  ok   " if cond else "  FAIL ") + name)
    if not cond:
        fails.append(name)


def raises(fn, *a):
    try:
        fn(*a)
    except Exception:
        return True
    return False


d = tempfile.mkdtemp()
fz, lg = os.path.join(d, "f.json"), os.path.join(d, "l.jsonl")
mk = lambda s, v, t: {"strategy": s, "tf": "H1", "exit": "X1", "verdict": v, "decision": {"p": {"t": t}}}  # noqa: E731
check("no candidate -> nothing selected", shadow.select([mk("a", "no reliable advantage demonstrated after modelled costs", 1.0)]) == [])
sel = shadow.select([mk(c, "research candidate", t) for c, t in zip("abcde", (5, 9, 6, 7, 8))])
check("at most 3, best t first", [s["strategy"] for s in sel] == ["b", "e", "d"])
check("more than 3 refused", raises(shadow.freeze, sel + [sel[0]], os.path.join(d, "x.json")))
shadow.freeze(sel, fz)
check("verify returns the definitions", shadow.verify(fz) == sel)
check("a second freeze to the same file is refused", raises(shadow.freeze, sel, fz))
check("log needs a frozen definition", raises(shadow.log_signal, lg, fz, {"strategy": "z", "tf": "H1", "exit": "X1"}, "EURUSD", 1, "long", 1, 0.9, 1.2))
check("bad direction refused", raises(shadow.log_signal, lg, fz, sel[0], "EURUSD", 1, "up", 1, 0.9, 1.2))
shadow.log_signal(lg, fz, sel[0], "EURUSD", 1700000000, "long", 1.1, 1.09, 1.12)
shadow.close_signal(lg, 0, 1.0)
check("a closed signal cannot be closed twice", raises(shadow.close_signal, lg, 0, 2.0))
check("report counts it and warns", "1 signals, 1 closed" in shadow.weekly_report(lg) and "nothing about an edge" in shadow.weekly_report(lg))
rec = json.load(open(fz))
rec["definitions"][0]["exit"] = "X9"
json.dump(rec, open(fz, "w"))
check("a changed definition makes verify refuse", raises(shadow.verify, fz))
print("ALL SHADOW CHECKS PASSED." if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
