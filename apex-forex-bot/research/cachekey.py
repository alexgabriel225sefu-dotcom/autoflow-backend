"""The key a cached signal file is stored under.

A signal cache that is keyed by file name and bar COUNT silently serves stale
signals when the candles change but keep their length, or when a strategy is
edited. The key here is a hash of everything the signals depend on:

  * the candle data itself (time, open, high, low, close, volume of every bar)
  * symbol, timeframe, the strategy modes and the window length
  * each strategy's id, version and class (apex.strategy_api registry)
  * the bytes of every source file the signals can depend on (the whole apex
    package and research/signals.py)
  * the git commit and whether the working tree is dirty

Any difference gives a different key, so the cache misses and the signals are
recomputed. The stored entry repeats its key and is checked on load.
"""
import hashlib
import os
import pickle
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # apex-forex-bot/


def candles_digest(candles):
    h = hashlib.sha256()
    for c in candles:
        h.update(("%r|%r|%r|%r|%r|%r;" % (c["time"], c["open"], c["high"], c["low"], c["close"],
                                           c.get("volume"))).encode())
    h.update(str(len(candles)).encode())
    return h.hexdigest()


def source_files(root=ROOT):
    out = []
    for base, _dirs, files in os.walk(os.path.join(root, "apex")):
        out += [os.path.join(base, f) for f in files if f.endswith(".py")]
    out.append(os.path.join(root, "research", "signals.py"))
    hyp = os.path.join(root, "research", "hypotheses.py")        # strategies defined outside apex/ are signal source too
    if os.path.isfile(hyp):
        out.append(hyp)
    for name in ("hypotheses_v3.py", "exits.py"):               # v3 strategies and exit models are signal/trade source too
        p3 = os.path.join(root, "research", name)
        if os.path.isfile(p3):
            out.append(p3)
    return sorted(out)


def sources_digest(paths, root=ROOT):
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(os.path.relpath(p, root).replace(os.sep, "/").encode() + b"\0")
        with open(p, "rb") as f:
            h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def git_state(root=ROOT):
    """(commit sha, dirty flag). Anything that fails is reported as unknown and dirty."""
    try:
        sha = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True,
                             timeout=20, check=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "-C", root, "status", "--porcelain"], capture_output=True, text=True,
                                    timeout=20, check=True).stdout.strip())
        return sha, dirty
    except Exception:
        return "unknown", True


def strategy_identity(modes, registry=None):
    from apex import strategy_api
    if registry is None:
        strategy_api.load_builtins()
        registry = {m: strategy_api.get(m) for m in modes}
    out = {}
    for m in modes:
        s = registry.get(m)
        cls = s if isinstance(s, type) else type(s)
        out[m] = {"id": getattr(s, "strategy_id", m), "version": getattr(s, "strategy_version", ""),
                  "class": f"{cls.__module__}.{cls.__qualname__}"}
    return out


def signal_key(candles, symbol, timeframe, modes, window, identity, sources, git, extra=""):
    parts = {"data": candles_digest(candles), "symbol": symbol, "timeframe": timeframe, "modes": list(modes),
             "window": window, "strategies": identity, "sources": sources, "git_sha": git[0], "git_dirty": bool(git[1]),
             "extra": extra}
    blob = repr(sorted((k, repr(v)) for k, v in parts.items())).encode()
    return hashlib.sha256(blob).hexdigest(), parts


def path_for(cache_dir, timeframe, symbol, key):
    return os.path.join(cache_dir, f"{timeframe}_{symbol}_{key[:24]}.pkl")


def load(cache_dir, timeframe, symbol, key):
    """The stored entry, or None on a miss (no file, unreadable, or a key that does not match)."""
    p = path_for(cache_dir, timeframe, symbol, key)
    if not os.path.exists(p):
        return None
    try:
        with open(p, "rb") as f:
            e = pickle.load(f)
    except Exception:
        return None
    return e if isinstance(e, dict) and e.get("key") == key else None


def save(cache_dir, timeframe, symbol, key, parts, signals, errors):
    os.makedirs(cache_dir, exist_ok=True)
    p = path_for(cache_dir, timeframe, symbol, key)
    tmp = p + ".tmp"
    with open(tmp, "wb") as f:
        pickle.dump({"key": key, "parts": parts, "signals": signals, "errors": errors}, f)
    os.replace(tmp, p)
    return p
