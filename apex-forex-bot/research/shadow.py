"""Offline paper ("shadow") logger. No broker, no tokens, no orders: it only records what a frozen
definition would have done on bars it is handed, and summarises them weekly.

SELECTION RULE (written before any result was looked at): a definition may be frozen only if the
v3 run labelled its cell CANDIDATE (t at or above the family bar). If none is, nothing is frozen.
Freezing writes the definition and a SHA-256; `verify` refuses to run if either changes.
"""
import datetime as dt
import hashlib
import json
import os

MAX_FROZEN = 3
RULE = "freeze only cells whose verdict is CANDIDATE at the pre-registered family bar; at most 3"


def _digest(defs):
    return hashlib.sha256(json.dumps(defs, sort_keys=True).encode()).hexdigest()


def select(cells):
    """Cells (dicts with strategy, tf, exit, verdict, decision.p.t) -> the candidates to freeze, best t first."""
    cand = [c for c in cells if c.get("verdict") == "research candidate"]
    cand.sort(key=lambda c: -c["decision"]["p"]["t"])
    return [{"strategy": c["strategy"], "tf": c["tf"], "exit": c["exit"]} for c in cand[:MAX_FROZEN]]


def freeze(defs, path):
    if len(defs) > MAX_FROZEN:
        raise ValueError(f"at most {MAX_FROZEN} definitions may be frozen")
    if os.path.exists(path):
        raise FileExistsError("already frozen; a new freeze needs a new file and a new pre-registration")
    rec = {"rule": RULE, "frozen_at": dt.datetime.now(dt.timezone.utc).isoformat(), "definitions": defs,
           "sha256": _digest(defs), "mode": "paper only, no orders"}
    with open(path, "w") as f:
        json.dump(rec, f, indent=2)
    return rec


def verify(path):
    """Return the frozen definitions, or raise if the file was changed after freezing."""
    rec = json.load(open(path))
    if _digest(rec["definitions"]) != rec["sha256"]:
        raise ValueError("frozen definitions were changed; refusing to run")
    return rec["definitions"]


def log_signal(log_path, frozen_path, definition, symbol, signal_time, direction, entry, stop, target):
    """Append one paper signal as a JSON line. The definition must be one of the frozen ones."""
    if definition not in verify(frozen_path):
        raise ValueError("definition is not frozen")
    if direction not in ("long", "short"):
        raise ValueError("direction must be long or short")
    row = {"definition": definition, "symbol": symbol, "signal_time": signal_time, "direction": direction,
           "entry": entry, "stop": stop, "target": target, "outcome_r": None}
    with open(log_path, "a") as f:
        f.write(json.dumps(row) + "\n")
    return row


def close_signal(log_path, index, outcome_r):
    rows = [json.loads(x) for x in open(log_path) if x.strip()]
    if rows[index]["outcome_r"] is not None:
        raise ValueError("already closed")
    rows[index]["outcome_r"] = float(outcome_r)
    with open(log_path, "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


def weekly_report(log_path):
    """Plain-text counts per ISO week. States the sample is far too small for any claim."""
    rows = [json.loads(x) for x in open(log_path) if x.strip()] if os.path.exists(log_path) else []
    wk = {}
    for r in rows:
        d = dt.datetime.fromtimestamp(r["signal_time"], dt.timezone.utc).isocalendar()
        key = f"{d[0]}-W{d[1]:02d}"
        w = wk.setdefault(key, {"signals": 0, "closed": 0, "sum_r": 0.0})
        w["signals"] += 1
        if r["outcome_r"] is not None:
            w["closed"] += 1
            w["sum_r"] += r["outcome_r"]
    out = ["# Shadow report (paper only, no orders)", ""]
    for k in sorted(wk):
        w = wk[k]
        out.append(f"- {k}: {w['signals']} signals, {w['closed']} closed, sum {w['sum_r']:+.2f} R")
    if not wk:
        out.append("- no signals logged")
    out += ["", "A few weeks of paper trades say nothing about an edge. Do not quote these as performance."]
    return "\n".join(out)
