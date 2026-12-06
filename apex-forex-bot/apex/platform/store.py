"""Where RuleDocs live, and whose they are.

THE ONE RULE THIS FILE ENFORCES: you cannot read a document without saying
whose it is.

Ownership is not a check performed after loading — it is the key. Every
function takes `owner_id` first and builds the storage key from it, so asking
for another client's RuleDoc does not fail a comparison somebody could forget
to write: it looks in a namespace where the document is not. The comparison is
still made, one line below, but only as a second line of defence against a
mistake in key construction.

The failure that shape prevents is the ordinary one. `get(rule_doc_id)`
followed by `if doc.userId != me: refuse` is correct until the day a new
endpoint calls `get` and forgets the second line, and nothing about that
endpoint looks wrong in review.

ACTIVATED VERSIONS ARE WRITTEN ONCE AND NEVER AGAIN. The journal points at
(ruleDocId, version); if that pair could be rewritten, every past entry would
describe terms that no longer exist, and "why was this order opened?" would
have no truthful answer.
"""

import json
import os
import time

from apex import user_store
from apex.platform import ruledoc

# Namespaced away from the engine's own keys so a RuleDoc can never collide
# with a user record.
_P = "a4t"


class NotFound(LookupError):
    """No such document for this owner. Deliberately indistinguishable from
    'exists but belongs to someone else' — telling those apart would let a
    caller enumerate other clients' rule ids."""


class RuleLimitReached(ValueError):
    """This owner already stores the maximum number of rule documents."""

    def __init__(self, limit):
        self.limit = int(limit)
        super().__init__(
            f"you already have {self.limit} rules, the most one account can "
            f"keep. Archived rules count too — edit an existing draft, or "
            f"contact support to remove old ones.")


# Every create is a write to the shared store, and nothing bounded how many
# one account could make: a script could fill the store. Archived rules count,
# because they are still stored (the journal points at their versions).
DEFAULT_MAX_RULES_PER_USER = 50


def max_rules_per_user():
    try:
        n = int(os.getenv("A4T_MAX_RULES_PER_USER") or DEFAULT_MAX_RULES_PER_USER)
    except (TypeError, ValueError):
        n = DEFAULT_MAX_RULES_PER_USER
    return n if n > 0 else DEFAULT_MAX_RULES_PER_USER


class OwnershipViolation(PermissionError):
    """A stored document does not belong to the owner it was fetched for.
    Only reachable through a key-construction bug, and loud on purpose."""


def _ns():
    return user_store._NS or "apex"


def _k_current(owner, rid):
    return f"{_ns()}:{_P}:rule:{owner}:{rid}"


def _k_version(owner, rid, version):
    return f"{_ns()}:{_P}:rulev:{owner}:{rid}:{int(version)}"


def _k_index(owner):
    return f"{_ns()}:{_P}:rules:{owner}"


# ── storage, with the same dev fallback the user records use ────────────────
# user_store refuses at import in production when no shared backend exists, so
# reaching the file branch here means a declared development environment.

def _local_path(key):
    safe = key.replace(":", "__")
    d = os.path.join(user_store._DIR, _P)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{safe}.json")


def _raw(key, *, strict):
    if user_store._USE_REDIS:
        return (user_store.get_blob_strict(key) if strict
                else user_store.get_blob(key))
    p = _local_path(key)
    return open(p).read() if os.path.exists(p) else None


def _decode(key, raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        # A corrupt record is not an empty one. Returning None here would let
        # a caller create a "first" document over the top of a damaged one.
        raise ValueError(f"stored document at {key} is not readable JSON")


def _read(key):
    return _decode(key, _raw(key, strict=False))


def _read_strict(key):
    """`_read`, but a store that could not be reached raises.

    `_read` cannot tell the two apart, because get_blob collapses them into
    None. For a cache that is the right trade. For a document whose absence
    the product states as a fact about the user's account it is not: see
    user_store.StoreUnavailable.
    """
    return _decode(key, _raw(key, strict=True))


def _read_many_strict(keys):
    """Decoded documents for several keys, aligned with `keys`.

    One shared-store round trip for the lot. Absent is None in its slot; a
    corrupt document is the string "unreadable" in its slot, so the caller can
    COUNT it rather than lose it; an unreachable store raises.
    """
    keys = list(keys)
    if user_store._USE_REDIS:
        raws = user_store.get_blobs_strict(keys)
    else:
        raws = []
        for k in keys:
            p = _local_path(k)
            raws.append(open(p).read() if os.path.exists(p) else None)
    out = []
    for k, raw in zip(keys, raws):
        try:
            out.append(_decode(k, raw))
        except ValueError:
            out.append("unreadable")
    return out


def _write(key, doc):
    raw = json.dumps(doc, separators=(",", ":"))
    if user_store._USE_REDIS:
        user_store.set_blob(key, raw)
    else:
        with open(_local_path(key), "w") as f:
            f.write(raw)


def _write_strict(key, doc):
    """`_write`, but a store that did not take the write RAISES.

    `_write` throws away `set_blob`'s result, and `_redis_set` returns False
    on an Upstash 429 or a Redis outage rather than raising — `user_store`'s
    own docstring says callers discarding that result made "a Redis outage
    look exactly like a successful save".

    For a cached read that trade is right. For a record the product then
    states as a fact — a licence, above all one somebody paid for — it is
    not. A $497 payment whose grant silently failed is answered 200 to the
    payment provider, which then stops retrying, and the buyer is left
    unprovisioned with no record anywhere that it happened.

    Also READS THE DOCUMENT BACK. A write that reports success and a
    document that is actually there are different claims, and this project
    has been caught by that gap often enough to stop taking the first one on
    trust. The legacy handler in apex/stripe_license.py has done exactly
    this for a long time; this is the same pattern where the platform needs
    it.
    """
    raw = json.dumps(doc, separators=(",", ":"))
    if user_store._USE_REDIS:
        if not user_store.set_blob(key, raw):
            raise user_store.StoreUnavailable(
                f"the shared store did not take the write for {key}")
    else:
        with open(_local_path(key), "w") as f:
            f.write(raw)
    back = _read_strict(key)
    if not isinstance(back, dict):
        raise user_store.StoreUnavailable(
            f"{key} was written and did not read back as a document")
    return back


def namespace_prefix():
    """Everything this module and its siblings write lives under this.

    Named rather than spelled out at each call site because the backup has to
    ask for exactly this set and nothing else — a prefix that drifts from the
    one the writers use is a backup that misses a table.
    """
    return f"{_ns()}:{_P}:"


def all_keys():
    """Every platform key, from whichever backend is in use.

    The shared store is scanned. The file fallback is listed and the key is
    reconstructed from the filename, which is why `_local_path`'s mangling is
    a single reversible substitution and not a hash.
    """
    if user_store._USE_REDIS:
        return user_store.scan_keys(f"{namespace_prefix()}*")
    d = os.path.join(user_store._DIR, _P)
    if not os.path.isdir(d):
        return []
    out = []
    for name in os.listdir(d):
        if not name.endswith(".json"):
            continue
        key = name[:-len(".json")].replace("__", ":")
        if key.startswith(namespace_prefix()):
            out.append(key)
    return sorted(out)


def read_raw(key):
    """The stored value at `key`, as a string, or None.

    Used by the backup, which must not decode: a value is written back exactly
    as it was read, so a record this version of the code does not understand
    still survives a round trip.
    """
    return _raw(key, strict=True)


def write_raw(key, raw):
    if user_store._USE_REDIS:
        user_store.set_blob(key, raw)
        return
    with open(_local_path(key), "w") as f:
        f.write(raw)


# Replace the stored string only when it is still the value we read. A blind
# SET during migration would overwrite a token refresh that landed between the
# read and the write. Returns "written", "conflict", "missing", or
# "unavailable". The arguments are the raw stored strings; this function does
# not log them.
_LUA_REPLACE_IF_UNCHANGED = """
local cur = redis.call('GET', KEYS[1])
if cur == false then
  return 0
end
if cur ~= ARGV[1] then
  return -1
end
redis.call('SET', KEYS[1], ARGV[2])
return 1
"""


def replace_if_unchanged(key, expected_raw, new_raw):
    """Write ``new_raw`` only if ``key`` still holds ``expected_raw``."""
    if not isinstance(expected_raw, str) or not isinstance(new_raw, str):
        raise TypeError("stored records are strings")
    if user_store._USE_REDIS:
        res = user_store._eval(
            _LUA_REPLACE_IF_UNCHANGED, [key], [expected_raw, new_raw])
        if res is None:
            return "unavailable"
        try:
            code = int(res)
        except (TypeError, ValueError):
            return "unavailable"
        if code == 1:
            return "written"
        if code == 0:
            return "missing"
        return "conflict"
    current = read_raw(key)
    if current is None:
        return "missing"
    if current != expected_raw:
        return "conflict"
    write_raw(key, new_raw)
    return "written"


def is_set(key):
    """True if `key` holds a set rather than a string.

    On the file backend the two are both JSON files, and a set is the only
    thing written as a bare JSON array — `_set_add` writes `[...]` and
    `_write` writes an object.
    """
    if user_store._USE_REDIS:
        return user_store.key_type(key) == "set"
    raw = _raw(key, strict=False)
    return bool(raw) and raw.lstrip().startswith("[")


def del_raw(key):
    """Public wrapper over `_delete` for callers outside this module that
    hold a raw (read_raw/write_raw) key and need to remove it — e.g. a
    durable per-intent idempotency mapping once its outcome is known.
    True only if something was actually there; see `_delete`."""
    return _delete(key)


def _delete(key):
    """Remove whatever is stored at `key`. True only if something was there.

    False is "there was nothing to remove", which is a fact a caller may act
    on. A store that could not be reached raises instead of answering either,
    because "we deleted your record" said over a failed write is the worst
    thing this function could return.
    """
    if user_store._USE_REDIS:
        removed = user_store.del_blob(key)
        if removed is None:
            raise user_store.StoreUnavailable(
                f"could not reach the store to delete {key}")
        return bool(removed)
    p = _local_path(key)
    if not os.path.exists(p):
        return False
    os.remove(p)
    return True


def _set_remove(key, member):
    if user_store._USE_REDIS:
        user_store._redis_srem(key, member)
        return
    p = _local_path(key)
    if not os.path.exists(p):
        return
    ids = json.loads(open(p).read())
    if member in ids:
        ids = [i for i in ids if i != member]
        with open(p, "w") as f:
            f.write(json.dumps(ids))


def _set_add(key, member):
    """Add to a set at an arbitrary key. Used where the owner-scoped index
    below does not fit — a list that belongs to the deployment rather than to
    a user."""
    if user_store._USE_REDIS:
        user_store._redis_sadd(key, member)
        return
    p = _local_path(key)
    ids = json.loads(open(p).read()) if os.path.exists(p) else []
    if member not in ids:
        ids.append(member)
        with open(p, "w") as f:
            f.write(json.dumps(ids))


def _set_members(key):
    if user_store._USE_REDIS:
        return [str(m) for m in (user_store._redis_smembers(key) or [])]
    p = _local_path(key)
    return json.loads(open(p).read()) if os.path.exists(p) else []


def _index_add(owner, rid):
    if user_store._USE_REDIS:
        user_store._redis_sadd(_k_index(owner), rid)
        return
    p = _local_path(_k_index(owner))
    ids = json.loads(open(p).read()) if os.path.exists(p) else []
    if rid not in ids:
        ids.append(rid)
        with open(p, "w") as f:
            f.write(json.dumps(ids))


def _index_members(owner):
    if user_store._USE_REDIS:
        return [str(m) for m in user_store._redis_smembers(_k_index(owner))]
    p = _local_path(_k_index(owner))
    return json.loads(open(p).read()) if os.path.exists(p) else []


# ── the guard every read passes through ─────────────────────────────────────
def _owned(owner, doc):
    if doc is None:
        raise NotFound("no such rule")
    if str(doc.get("userId")) != str(owner):
        raise OwnershipViolation(
            "a document was found under one owner's key carrying another "
            "owner's id — refusing to serve it")
    return doc


# ── public API ──────────────────────────────────────────────────────────────
def create(owner_id, doc):
    """Store a new draft. The owner is taken from the caller, not the body.

    Overwriting `userId` rather than trusting it is the point: a client who
    POSTs a document claiming someone else's id must not be able to plant it
    in their account, and refusing the request instead would only invite the
    frontend to send the field at all.
    """
    owner_id = str(owner_id)
    doc = dict(doc or {})
    doc["userId"] = owner_id
    rid = doc.get("ruleDocId")
    if not rid:
        raise ValueError("a RuleDoc needs a ruleDocId")
    if _read(_k_current(owner_id, rid)) is not None:
        raise ValueError(f"rule {rid} already exists")
    limit = max_rules_per_user()
    if len(set(_index_members(owner_id))) >= limit:
        raise RuleLimitReached(limit)
    doc.setdefault("state", ruledoc.DRAFT)
    # Same canonical spelling as save_draft applies. A rule created in one
    # form and edited in another would otherwise change instrument silently.
    doc = ruledoc.normalise_symbols(doc)
    doc["updatedAt"] = time.time()
    _write(_k_current(owner_id, rid), doc)
    _index_add(owner_id, rid)
    return doc


def get(owner_id, rule_doc_id):
    """The current document, or NotFound."""
    return _owned(str(owner_id),
                  _read(_k_current(str(owner_id), str(rule_doc_id))))


def exists(owner_id, rule_doc_id):
    try:
        get(owner_id, rule_doc_id)
        return True
    except NotFound:
        return False


def list_docs(owner_id, *, states=None):
    """Every rule this owner has, newest change first."""
    owner_id = str(owner_id)
    out = []
    for rid in _index_members(owner_id):
        raw = _read(_k_current(owner_id, rid))
        if raw is None:
            continue                      # indexed but deleted; skip quietly
        doc = _owned(owner_id, raw)
        if states and doc.get("state") not in states:
            continue
        out.append(doc)
    return sorted(out, key=lambda d: d.get("updatedAt") or 0, reverse=True)



_PATCH_OBJECT_FIELDS = frozenset((
    "entry", "exit", "order", "sizing", "stopLoss", "takeProfit",
    "trailingStop", "breakEven", "limits", "schedule",
))


def _merge_patch(current, incoming):
    """Apply a RuleDoc patch without dropping siblings in known objects."""
    out = dict(current)
    for key, value in incoming.items():
        if (key in _PATCH_OBJECT_FIELDS and isinstance(value, dict)
                and isinstance(current.get(key), dict)):
            nested = dict(current[key])
            nested.update(value)
            out[key] = nested
        else:
            out[key] = value
    return out

def save_draft(owner_id, doc):
    """Patch a DRAFT in place.

    An active document is refused here. Editing one would rewrite terms a
    position may already have been opened under; `ruledoc.next_version` is how
    an active rule is changed.

    PUT callers may send only the fields they are editing. Omitted fields are
    kept from the stored draft so a partial browser payload cannot erase
    versioning, timestamps, risk controls, or entry/exit conditions. The few
    fields that define ownership and history are always taken from the stored
    document, never from the request body.
    """
    owner_id = str(owner_id)
    incoming = dict(doc or {})
    rid = str(incoming.get("ruleDocId") or "")
    current = get(owner_id, rid)          # ownership + existence
    ruledoc.assert_editable(current)

    out = _merge_patch(current, incoming)
    # ONE SPELLING PER INSTRUMENT, decided at the write rather than at each
    # read. The field is free text and was stored exactly as typed, so an
    # autocorrect that produced `EURUSd` stayed in the document and was quoted
    # back to the client in the rule summary, the journal and the engine
    # config as though it were a product term. `eurusd` and `EUR_USD` stored
    # differently again — same instrument, documents that never compare equal.
    out = ruledoc.normalise_symbols(out)

    out["userId"] = owner_id              # never movable by the request body
    out["ruleDocId"] = rid
    out["version"] = current.get("version")
    out["createdAt"] = current.get("createdAt")
    out["activatedAt"] = current.get("activatedAt")
    out["state"] = ruledoc.DRAFT
    out["updatedAt"] = time.time()
    _write(_k_current(owner_id, rid), out)
    return out


def _offered_strategy_ids():
    """The preset ids a rule may name, read at the activation boundary.

    Resolved HERE rather than taken from the caller, which is a deliberate
    exception to how `known_condition_ids` arrives. Activation is the moment a
    document becomes capable of producing orders, and a preset id nothing
    offers would be written onto the account as `cfg.STRATEGY`: the loop then
    holds every bar naming a strategy that appears on no screen. There is one
    activation path, so the check belongs on it rather than on every caller
    remembering to pass the list.

    Imported inside the function on purpose — `strategy_catalog` reaches the
    engine registry, which reaches `platform.rule_strategy`, which reaches
    this module. At call time that cycle is already resolved; at import time
    it is not.

    A registry that cannot be read answers with an empty tuple, so every
    preset rule is refused rather than every preset rule being allowed.
    """
    try:
        from apex.platform import strategy_catalog
        return strategy_catalog.ids()
    except Exception as e:                                   # noqa: BLE001
        print(f"[STORE] the strategy catalogue could not be read "
              f"({type(e).__name__}) — refusing to activate any rule that "
              f"names a preset")
        return ()


def activate(owner_id, rule_doc_id, *, known_condition_ids=None, now=None):
    """Validate, freeze, and make this version the live one.

    The frozen copy is written BEFORE the current pointer moves. If the second
    write fails, the worst case is an orphaned version nobody references —
    harmless. The other order risks a document marked active whose terms were
    never recorded anywhere.
    """
    owner_id = str(owner_id)
    doc = get(owner_id, str(rule_doc_id))
    live = ruledoc.activate(doc, known_condition_ids=known_condition_ids,
                            known_strategy_ids=_offered_strategy_ids(),
                            now=now)
    ver = int(live.get("version") or 1)
    frozen_key = _k_version(owner_id, rule_doc_id, ver)
    if _read(frozen_key) is not None:
        raise ValueError(
            f"version {ver} of {rule_doc_id} is already recorded and cannot "
            f"be rewritten — call next_version() to make a new one")
    _write(frozen_key, live)
    _write(_k_current(owner_id, rule_doc_id), live)
    return live


def get_version(owner_id, rule_doc_id, version):
    """A frozen activated version — what the journal points at."""
    owner_id = str(owner_id)
    return _owned(owner_id,
                  _read(_k_version(owner_id, str(rule_doc_id), version)))


def set_state(owner_id, rule_doc_id, state):
    """Pause, resume or archive. Never edits terms, only the state.

    Resuming goes back to ACTIVE without revalidating on purpose: the terms
    were already frozen and validated at activation, and re-running validation
    against a condition library that has since changed could refuse to restart
    a rule that has been running correctly all along.

    The ENTITLEMENT is not checked here — this module cannot import
    entitlement (licence imports store). Every caller that moves a rule to
    ACTIVE must apply activation's gate first; the API's resume route does
    (`api._rule_action`), and tests/test_rule_resume_and_cap.py holds it.
    """
    if state not in ruledoc.STATES:
        raise ValueError(f"state must be one of {', '.join(ruledoc.STATES)}")
    owner_id = str(owner_id)
    doc = get(owner_id, str(rule_doc_id))
    if doc.get("state") == ruledoc.DRAFT and state == ruledoc.ACTIVE:
        raise ValueError("a draft is started with activate(), which validates "
                         "and freezes it — not by setting its state")
    out = dict(doc)
    out["state"] = state
    out["updatedAt"] = time.time()
    _write(_k_current(owner_id, rule_doc_id), out)
    return out


def next_version(owner_id, rule_doc_id, *, now=None):
    """Turn an active rule back into an editable draft at version + 1.

    The live version stays exactly where it is until the draft is activated,
    so nothing stops running while the client edits.
    """
    owner_id = str(owner_id)
    doc = get(owner_id, str(rule_doc_id))
    draft = ruledoc.next_version(doc, now=now)
    _write(_k_current(owner_id, rule_doc_id), draft)
    return draft


def versions(owner_id, rule_doc_id):
    """Every version this owner can look at: the frozen (activated) ones, then
    the current document if it is not already among them. Newest first.

    A version that was never activated has no frozen copy, so it appears only
    while it is the current draft. Nothing is invented for the gaps.
    """
    owner_id, rid = str(owner_id), str(rule_doc_id)
    cur = get(owner_id, rid)
    seen, out = set(), []
    for v in range(int(cur.get("version") or 1), 0, -1):
        try:
            doc = get_version(owner_id, rid, v)
        except NotFound:
            doc = None
        if doc is None and v == int(cur.get("version") or 1):
            doc = cur
        if doc is None or v in seen:
            continue
        seen.add(v)
        out.append({"version": v, "state": doc.get("state"),
                    "activatedAt": doc.get("activatedAt"),
                    "frozen": doc is not cur})
    return out


def revert_to_version(owner_id, rule_doc_id, version, *, now=None):
    """Make a DRAFT whose terms are those of an earlier activated version.

    Nothing already recorded is touched: the old version stays frozen, and the
    running version keeps running until the draft is activated. If the current
    document is already an editable draft its terms are replaced; otherwise a
    new version is started first, exactly as editing an active rule does.
    """
    owner_id, rid = str(owner_id), str(rule_doc_id)
    old = get_version(owner_id, rid, int(version))
    if old is None:
        raise NotFound(f"no version {version} of {rid}")
    cur = get(owner_id, rid)
    base = cur if cur.get("state") in ruledoc.EDITABLE_STATES \
        else ruledoc.next_version(cur, now=now)
    keep = ruledoc._DIFF_IGNORED
    out = {k: v for k, v in base.items() if k in keep}
    out.update({k: json.loads(json.dumps(v)) for k, v in old.items()
                if k not in keep})
    out["state"] = ruledoc.DRAFT
    out["updatedAt"] = now if now is not None else time.time()
    _write(_k_current(owner_id, rid), out)
    return out


def active_docs(owner_id):
    return list_docs(owner_id, states=(ruledoc.ACTIVE,))
