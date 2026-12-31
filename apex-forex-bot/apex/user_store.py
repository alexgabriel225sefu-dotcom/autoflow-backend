"""Per-user settings and state storage.

Triple-backend (first match wins):
  1. Standard Redis via REDIS_URL (e.g. Redis Cloud — free, no command limit).
  2. Upstash Redis REST via UPSTASH_REDIS_REST_URL + token.
  3. Local JSON files — fallback for local dev.
"""
import json
import os
import time
from urllib.parse import quote as _quote

import requests as _req

from apex import config as cfg

# Where the local JSON store lives.
#
# This was hardcoded, and 54 test files set DATA_DIR in their headers believing
# it isolated them. It did not: every one of them shared this single directory,
# so a fixture written by one test was visible to the next. test_restore_integrity
# reads whatever users exist and asserts their tokens are encrypted, so a
# leftover fixture from test_live_recovery_chain failed it — a real defect that
# surfaced only because a fixture happened to gain a plaintext token.
#
# Production is unaffected either way: it runs on Redis (_USE_REDIS below) and
# never sets DATA_DIR, so this falls through to the same default it always had.
_DIR = os.getenv("DATA_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "users")

# ─── Field-level encryption for credentials at rest ──────
# Broker tokens and user-supplied AI keys are the fields that matter if the
# store (Redis/Upstash) is ever compromised — same class of exposure as the
# 3Commas API-key breach. Encrypted with a key that lives only in env vars,
# never in the store itself.
_SENSITIVE_FIELDS = {
    "ctrader_access_token", "ctrader_refresh_token",
    # mt5_bridge_secret authorises relaying through our server for one user's
    # MT5 EA (apex/brokers/mt5_bridge.py) — not a broker credential (no MT5
    # login/password/server ever reaches us), but still a bearer secret that
    # lets its holder act as that user's bridge, so it is encrypted the same
    # way the cTrader tokens are.
    "mt5_bridge_secret",
    # anthropic_key is no longer read anywhere — Anthropic was removed as a
    # provider. It stays listed so any value a client already pasted keeps
    # being handled as a secret rather than silently reverting to plaintext
    # on the next save.
    "anthropic_key", "groq_key", "gemini_key",
}
# Sensitive fields whose value is NOT a string. `_encrypt_sensitive` only
# touches `isinstance(val, str)`, so naming one of these in _SENSITIVE_FIELDS
# above would do NOTHING while reading as though it were protected — the worst
# of the available outcomes. They are encrypted as a JSON payload instead:
# json.dumps -> Fernet -> "enc:<token>" on write, and the inverse on read, so
# callers keep receiving the list or dict they always did.
#
# ctrader_accounts is the broker's own answer to "which accounts does this token
# hold, and is each one real money": a list of {"ctid": <account id>,
# "live": <bool>}. It is not a credential — it cannot reach the account without
# the access token, which is encrypted — but it identifies every broker account
# the client holds and which of them are real money, and it sat in plaintext
# beside the encrypted tokens.
#
# NOTE ON WHAT THIS DOES NOT COVER. `ctrader_account_id` — the currently
# selected account — holds the same identifier and stays in plaintext
# deliberately. It is a selector, compared against this list to render the
# account switcher, displayed in roughly fourteen places, and stored as an int.
# That is exactly the "used as a key or index" case that must not be encrypted
# without auditing every caller. So the protection here is PARTIAL: the full set
# of a client's accounts and their live/demo flags stop being readable at rest;
# the one they have selected does not.
_SENSITIVE_JSON_FIELDS = {
    "ctrader_accounts",
}

_ENC_PREFIX = "enc:"

class EncryptionNotConfigured(RuntimeError):
    """Credentials would be stored in plaintext. Refuse to start instead."""


def _is_production() -> bool:
    """Production unless a developer has explicitly said otherwise.

    Deliberately inverted from the usual `if ENV == "production"`. That form
    fails OPEN — an unset variable, a typo, a new hosting provider that names
    the variable differently, and the process quietly decides it is a laptop.
    Here anything unrecognised is production, so the failure is a refused
    startup on a dev box rather than plaintext broker tokens on a live one.
    """
    env = (os.getenv("APP_ENV") or os.getenv("ENV") or "").strip().lower()
    if env in ("dev", "development", "local", "test"):
        return False
    # Render sets this on every real deployment; its presence is proof.
    if os.getenv("RENDER") or os.getenv("RENDER_SERVICE_ID"):
        return True
    return True


def _plaintext_allowed() -> bool:
    """Only a development box, only with an explicit opt-in, never both absent."""
    flag = (os.getenv("ALLOW_PLAINTEXT_DEV_STORAGE") or "").strip().lower()
    return flag in ("1", "true", "yes", "on") and not _is_production()


_fernet = None
_FERNET_ERROR = None

if cfg.TOKEN_ENCRYPTION_KEY:
    try:
        from cryptography.fernet import Fernet, MultiFernet
        _fernet = Fernet(cfg.TOKEN_ENCRYPTION_KEY.encode())
        # KEY ROTATION. TOKEN_ENCRYPTION_OLD_KEYS is an optional
        # comma-separated list of RETIRED keys, accepted for decryption only.
        # TOKEN_ENCRYPTION_KEY stays the one that encrypts. Same encrypt /
        # decrypt interface, so no caller changes.
        _old_keys = [k.strip() for k in
                     (os.getenv("TOKEN_ENCRYPTION_OLD_KEYS") or "").split(",")
                     if k.strip()]
        if _old_keys:
            _fernet = MultiFernet(
                [_fernet] + [Fernet(k.encode()) for k in _old_keys])
    except Exception as e:
        # The message only. The key itself must never reach a log line.
        _FERNET_ERROR = f"TOKEN_ENCRYPTION_KEY is set but not a valid Fernet key ({type(e).__name__})"
else:
    _FERNET_ERROR = "TOKEN_ENCRYPTION_KEY is not set"

if _fernet is None:
    if _plaintext_allowed():
        print(f"[Store] ⚠️  {_FERNET_ERROR}. ALLOW_PLAINTEXT_DEV_STORAGE is on and "
              f"this is not production — broker tokens and AI keys will be stored "
              f"in PLAINTEXT. Never set this flag on a deployed service.")
    else:
        # Fail closed. A warning was not enough: it scrolled past on every boot
        # and the bot kept running, so the deployment that mattered stored live
        # broker tokens in plaintext for as long as nobody read the logs.
        raise EncryptionNotConfigured(
            f"{_FERNET_ERROR}. Credentials at rest would be PLAINTEXT, so startup "
            f"is refused. Generate one with:\n"
            f"    python3 -c \"from cryptography.fernet import Fernet; "
            f"print(Fernet.generate_key().decode())\"\n"
            f"and set TOKEN_ENCRYPTION_KEY. A LICENSE_KEY is not an encryption "
            f"key. For a licensed container upgrade see docs/CTRADER_CONTAINER_MIGRATION.md. "
            f"For local development only, set "
            f"ALLOW_PLAINTEXT_DEV_STORAGE=true together with APP_ENV=dev."
        )


def _encrypt_sensitive(data: dict) -> dict:
    """Return a copy of data with sensitive string fields encrypted."""
    if not _fernet:
        return data
    out = dict(data)
    for field in _SENSITIVE_FIELDS:
        val = out.get(field)
        if isinstance(val, str) and val and not val.startswith(_ENC_PREFIX):
            out[field] = _ENC_PREFIX + _fernet.encrypt(val.encode()).decode()
    for field in _SENSITIVE_JSON_FIELDS:
        if field not in out:
            continue
        val = out[field]
        # Already encrypted (a re-save of a record read back), or empty: leave
        # it. An empty list carries nothing worth encrypting and encrypting it
        # would make "no accounts" indistinguishable from "cannot be read".
        if isinstance(val, str) and val.startswith(_ENC_PREFIX):
            continue
        if val in (None, [], {}, ""):
            continue
        try:
            payload = json.dumps(val, separators=(",", ":"), sort_keys=True)
        except (TypeError, ValueError) as e:
            # Storing it in the clear because it would not serialise is the one
            # outcome this must not choose silently.
            print(f"[Store] ⛔ {field} could not be serialised for encryption "
                  f"({type(e).__name__}) — storing nothing rather than "
                  f"plaintext")
            out[field] = None
            continue
        out[field] = _ENC_PREFIX + _fernet.encrypt(payload.encode()).decode()
    return out


def encrypt_value(value):
    """Encrypt one secret for at-rest storage, or return it unchanged when no
    TOKEN_ENCRYPTION_KEY is configured.

    Exposed because runtime.json wrote broker secrets to disk in plaintext
    while this module had been encrypting the very same values for the user
    store all along — two stores, one threat model, one of them ignoring it.
    """
    if not _fernet or not isinstance(value, str) or not value:
        return value
    if value.startswith(_ENC_PREFIX):
        return value
    return _ENC_PREFIX + _fernet.encrypt(value.encode()).decode()


def decrypt_value(value, *, fail_closed=False):
    """Inverse of encrypt_value.

    ``fail_closed`` is for broker/runtime credentials. It lets non-sensitive
    legacy values keep their compatibility path while production broker reads
    refuse an unmigrated plaintext token.

    Returns "" for a value that IS encrypted but cannot be opened — a missing
    or rotated key must not hand a caller ciphertext to use as a credential.
    """
    if not isinstance(value, str) or not value.startswith(_ENC_PREFIX):
        if fail_closed and value and _is_production():
            print("[Store] ⛔ a legacy plaintext runtime secret was refused in "
                  "production — run the sensitive-record migration")
            return ""
        return value
    if not _fernet:
        print("[Store] ⛔ a runtime secret is encrypted but TOKEN_ENCRYPTION_KEY "
              "is not set — treating it as absent")
        return ""
    try:
        return _fernet.decrypt(value[len(_ENC_PREFIX):].encode()).decode()
    except Exception as e:
        print(f"[Store] ⛔ failed to decrypt a runtime secret ({e}) — treating "
              f"it as absent. If TOKEN_ENCRYPTION_KEY was rotated, restore the "
              f"old key or re-enter the secret.")
        return ""


def _decrypt_sensitive(data: dict) -> dict:
    """Decrypt sensitive fields in place.

    Legacy cleartext is tolerated only on an explicitly non-production store.
    Production reads fail closed until the controlled migration has rewritten
    the record under the active Fernet key.
    """
    for field in _SENSITIVE_FIELDS:
        val = data.get(field)
        if isinstance(val, str) and val and not val.startswith(_ENC_PREFIX):
            if _is_production():
                print(f"[Store] ⛔ {field} is legacy PLAINTEXT in production "
                      "— refusing to return it; run the sensitive-record migration")
                data[field] = ""
                continue
        if isinstance(val, str) and val.startswith(_ENC_PREFIX):
            if not _fernet:
                # Encrypted data and no key to open it. Returning the value
                # unchanged hands the caller the literal string "enc:gAAAA..."
                # and lets it be used as a broker token — the bot then fails
                # authentication with no indication that the real cause is a
                # missing TOKEN_ENCRYPTION_KEY. That is the failure mode of
                # rotating or dropping the key after data has been encrypted,
                # and it must be loud.
                print(f"[Store] ⛔ {field} is ENCRYPTED but TOKEN_ENCRYPTION_KEY "
                      f"is not set — cannot decrypt. Restore the key that was "
                      f"used to write it, or the user must re-link their "
                      f"broker account.")
                data[field] = ""
                continue
            try:
                data[field] = _fernet.decrypt(val[len(_ENC_PREFIX):].encode()).decode()
            except Exception as e:
                # Wrong key, or corrupt value. Same reasoning: an unusable
                # credential must read as absent, never as itself.
                print(f"[Store] ⛔ failed to decrypt {field} ({e}) — treating as "
                      f"absent. If TOKEN_ENCRYPTION_KEY was rotated, restore "
                      f"the previous key.")
                data[field] = ""

    for field in _SENSITIVE_JSON_FIELDS:
        val = data.get(field)
        # Development keeps legacy values readable so the explicit migration
        # can be tested without a production datastore. Production returns an
        # absent value until migration completes.
        if not (isinstance(val, str) and val.startswith(_ENC_PREFIX)):
            if val not in (None, [], {}, "") and _is_production():
                print(f"[Store] ⛔ {field} is legacy PLAINTEXT in production "
                      "— refusing to return it; run the sensitive-record migration")
                data[field] = None
            continue
        if not _fernet:
            print(f"[Store] ⛔ {field} is ENCRYPTED but TOKEN_ENCRYPTION_KEY is "
                  f"not set — cannot decrypt. Restore the key that was used to "
                  f"write it.")
            data[field] = None
            continue
        try:
            opened = _fernet.decrypt(val[len(_ENC_PREFIX):].encode()).decode()
        except Exception as e:
            print(f"[Store] ⛔ failed to decrypt {field} ({e}) — treating as "
                  f"absent. If TOKEN_ENCRYPTION_KEY was rotated, restore the "
                  f"previous key.")
            data[field] = None
            continue
        try:
            data[field] = json.loads(opened)
        except ValueError as e:
            # Decrypted, but not the shape it went in as. Returning the string
            # would hand callers that do `for a in accounts` a walk over its
            # characters, so this reads as absent too.
            print(f"[Store] ⛔ {field} decrypted but is not valid JSON "
                  f"({type(e).__name__}) — treating as absent")
            data[field] = None
    return data


def _raw_user_record(user_id, *, strict=False):
    """Read one record without decrypting it, for maintenance operations."""
    user_id = str(user_id)
    if _USE_REDIS:
        getter = _redis_get_strict if strict else _redis_get
        raw = getter(f"{_NS}:user:{user_id}")
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}
    try:
        with open(_path(user_id), encoding="utf-8") as fh:
            value = json.load(fh)
        return value if isinstance(value, dict) else {}
    except (OSError, TypeError, ValueError):
        return {}


def read_field_strict(user_id, field):
    """`read_fields_strict` for a single field."""
    return read_fields_strict(user_id, field)[field]


def read_fields_strict(user_id, *fields):
    """Non-secret fields of a user record, each None when it is not there.

    Raises StoreUnavailable when the record could not be read, so a caller whose
    default is permissive never mistakes "could not ask" for "nothing stored".
    """
    try:
        if _USE_REDIS:
            raw = _redis_get_strict(f"{_NS}:user:{user_id}")
        else:
            try:
                with open(_path(user_id), encoding="utf-8") as fh:
                    raw = fh.read()
            except FileNotFoundError:
                raw = None
        record = json.loads(raw) if raw else {}
    except (OSError, TypeError, ValueError) as exc:
        raise StoreUnavailable(
            f"user record could not be read: {type(exc).__name__}") from exc
    if not isinstance(record, dict):
        raise StoreUnavailable("user record is not an object")
    return {field: record.get(field) for field in fields}


def _has_plaintext_sensitive(data):
    """Return whether a raw record contains a non-empty legacy secret."""
    for field in _SENSITIVE_FIELDS:
        value = data.get(field)
        if isinstance(value, str) and value and not value.startswith(_ENC_PREFIX):
            return True
    for field in _SENSITIVE_JSON_FIELDS:
        value = data.get(field)
        if value not in (None, [], {}, "") and not (
            isinstance(value, str) and value.startswith(_ENC_PREFIX)
        ):
            return True
    return False


def migrate_sensitive_record(user_id, *, strict=True, attempts=5):
    """Encrypt one legacy record with an optimistic-concurrency check.

    This is intentionally explicit rather than hidden in ``load``: operators
    can run it as a one-time maintenance job under the active Fernet key,
    without a read racing a concurrent OAuth or account update.

    A version conflict is retried. The other writer may have stored a newer
    plaintext value, or may already have encrypted the record; the next read
    follows whichever of those actually landed. A lost write raises, so the
    caller counts it instead of treating the record as already clean. The
    text of that error names the failure only.
    """
    user_id = str(user_id)
    for _ in range(max(1, int(attempts))):
        raw = _raw_user_record(user_id, strict=True)
        if not raw or not _has_plaintext_sensitive(raw):
            return False
        if not _fernet:
            raise EncryptionNotConfigured(
                "cannot migrate plaintext sensitive data without TOKEN_ENCRYPTION_KEY")
        if _USE_REDIS:
            version_raw = _redis_get_strict(_vkey(user_id))
            try:
                expected = int(version_raw)
            except (TypeError, ValueError):
                expected = 0
        else:
            expected = int(raw.get("_v") or 0)
        try:
            wrote = save(user_id, raw, strict=strict, expect_version=expected)
        except ConflictError:
            continue
        if wrote:
            return True
        raise PersistenceError("sensitive migration write did not land")
    raise ConflictError("sensitive record changed during migration")


def migrate_sensitive_records(*, limit=100000, strict=True):
    """Migrate every user record, refusing to silently truncate a scan."""
    if _USE_REDIS:
        keys = scan_keys(f"{_NS}:user:*", limit=limit)
        user_ids = [str(key)[len(f"{_NS}:user:"):] for key in keys]
    else:
        try:
            names = os.listdir(_DIR)
        except OSError as exc:
            raise StoreUnavailable(f"could not list local user records: {exc}") from exc
        user_ids = [name[:-5] for name in names if name.endswith(".json")]
        if len(user_ids) > limit:
            raise StoreUnavailable(f"more than {limit} local user records")

    migrated = 0
    failed = 0
    for user_id in sorted(set(user_ids)):
        try:
            if migrate_sensitive_record(user_id, strict=strict):
                migrated += 1
        except Exception:
            failed += 1
            if strict:
                raise
    return {"scanned": len(set(user_ids)), "migrated": migrated, "failed": failed}

# ─── Backend selection ───────────────────────────────────
_REDIS_URL = os.getenv("REDIS_URL", "")

# Upstash REST
_UPD_URL   = (os.getenv("UPSTASH_REDIS_REST_URL")   or "").rstrip("/")
_UPD_TOKEN = os.getenv("UPSTASH_REDIS_REST_TOKEN") or ""

_BACKEND = "none"
_r = None

if _REDIS_URL:
    try:
        import redis as _redis_lib
        _r = _redis_lib.from_url(_REDIS_URL, decode_responses=True,
                                 socket_connect_timeout=5, socket_timeout=8,
                                 retry_on_timeout=True)
        _r.ping()
        _BACKEND = "redis"
        print(f"[Store] Using standard Redis")
    except Exception as e:
        print(f"[Store] REDIS_URL set but connection failed: {e}")
        _r = None

if _BACKEND == "none" and _UPD_URL and _UPD_TOKEN:
    _BACKEND = "upstash"
    print("[Store] Using Upstash REST")

if _BACKEND == "none":
    print("[Store] Using local JSON files (no Redis configured)")

_USE_REDIS = _BACKEND in ("redis", "upstash")

# ─── Production requires a SHARED backend ─────────────────
# The local JSON fallback is genuinely useful for development and genuinely
# dangerous in production, and the danger is not obvious: it engages silently.
# REDIS_URL set but unreachable at import fell through to Upstash, and with
# neither configured the process kept running on local files. On Render that
# means instance A and instance B each have their own idea of who is entitled,
# who owns which user, and which orders have been claimed — with no error
# anywhere, because from each process's point of view the store works.
#
# So: development mode is DECLARED, never inferred. "Redis failed" is not
# evidence that this is a laptop.
class SharedBackendRequired(RuntimeError):
    """Production needs one shared source of truth, and does not have one."""


def _local_backend_allowed() -> bool:
    flag = (os.getenv("ALLOW_LOCAL_BACKEND_DEV") or "").strip().lower()
    return flag in ("1", "true", "yes", "on") and not _is_production()


if not _USE_REDIS and not _local_backend_allowed():
    raise SharedBackendRequired(
        "No shared Redis backend is available and this is not a declared "
        "development environment, so startup is refused.\n"
        f"  REDIS_URL configured: {bool(_REDIS_URL)}\n"
        f"  Upstash configured:   {bool(_UPD_URL and _UPD_TOKEN)}\n"
        "A LICENSE_KEY does not provision Redis. For licensed container upgrades "
        "see docs/CTRADER_CONTAINER_MIGRATION.md.\n"
        "A local JSON store cannot be shared between instances: entitlement, "
        "ownership and order idempotency would each be per-container, which is "
        "worse than having none of them. Fix the backend, or for local "
        "development set ALLOW_LOCAL_BACKEND_DEV=true together with APP_ENV=dev."
    )
if not _USE_REDIS:
    print("[Store] ⚠️  local JSON backend — DEVELOPMENT ONLY. Ownership, "
          "entitlement and order idempotency are per-process and do not "
          "coordinate with any other instance.")


# ─── Runtime health ───────────────────────────────────────
# `_USE_REDIS` answers "was a backend configured", which is not the question a
# health check asks. A backend that was reachable at import and died at 03:00
# still reads True, so a health screen built on it reports HEALTHY through an
# outage. This performs a real, bounded, non-destructive round trip.
_health = {"last_success": None, "failures": 0, "last_error": ""}


def redis_health(timeout_s=3.0):
    """A real connectivity probe. Never writes anything a caller depends on."""
    out = {"configured": bool(_USE_REDIS), "backend": _BACKEND,
           "reachable": False, "latency_ms": None,
           "last_success": _health["last_success"],
           "failure_count": _health["failures"]}
    if not _USE_REDIS:
        out["status"] = "NOT_CONFIGURED"
        return out
    key = f"{_NS}:health:probe"
    t0 = time.time()
    try:
        if _BACKEND == "redis":
            _r.set(key, str(int(t0)), ex=30)
            got = _r.get(key)
        else:
            _upstash(["SET", key, str(int(t0)), "EX", 30])
            got = _upstash(["GET", key])
        ms = int((time.time() - t0) * 1000)
        if got is None:
            raise RuntimeError("probe write/read returned nothing")
        _health["last_success"] = int(time.time())
        _health["failures"] = 0
        out.update(reachable=True, latency_ms=ms,
                   last_success=_health["last_success"], failure_count=0)
        # Slow is not the same as down, and calling it HEALTHY hides the
        # condition that precedes an outage.
        out["status"] = "HEALTHY" if ms < int(timeout_s * 1000) else "DEGRADED"
        if out["status"] == "DEGRADED":
            out["detail"] = f"round trip {ms}ms exceeds {int(timeout_s * 1000)}ms"
        return out
    except Exception as e:
        _health["failures"] += 1
        _health["last_error"] = str(e)[:160]
        out.update(reachable=False, status="DOWN",
                   failure_count=_health["failures"],
                   detail=_health["last_error"])
        return out


_NS = os.getenv("PRODUCT", "").strip().lower()
if not _NS:
    _NS = "forex"
    print("⚠️  WARNING: PRODUCT env var not set — defaulting to 'forex'. Set PRODUCT=forex explicitly!")
_ACTIVE_SET = f"{_NS}:active_users"


class StoreUnavailable(RuntimeError):
    """The shared store could not be asked. NOT the same as "nothing there".

    Every read helper below returns None on failure, which is correct for a
    cache and wrong for anything a user reads as a fact. `_redis_set` was
    fixed for this exact reason — a Redis outage used to look identical to a
    successful save — and this is the read half of that fix.

    The read path mattered less visibly but lies harder. A 429 from Upstash
    makes the cTrader connection record read back as absent, and the browser
    renders that absence as the sentence "no cTrader account is connected":
    a failed read presented to the account's owner as a fact about their
    account. Callers that must not do that read through the `_strict`
    helpers and let this propagate; the API answers 503, exactly as it
    already does for an auth backend it cannot reach.
    """


# ─── Redis helpers ────────────────────────────────────────
def _upstash(cmd_parts):
    """Upstash REST: each command argument is one path segment.

    Arguments MUST be percent-encoded. Without it a key or value containing a
    slash silently becomes two arguments — "at max positions (1/1)" turns a
    3-argument SET into a 4-argument one, which either errors or writes under a
    truncated key. Spaces were being encoded by requests as a side effect;
    slashes never were. Every key used so far happened to be alphanumeric, so
    the bug stayed latent until a skip-alert key carried a human-readable
    reason.

    `safe=":"` is load-bearing: the namespace separator in `forex:user:123`
    must stay literal, or every existing key changes and the store looks empty.
    """
    try:
        return _upstash_strict(cmd_parts)
    except StoreUnavailable as e:
        print(f"[Redis] command failed {cmd_parts[0]}: {e}")
        return None


def _upstash_strict(cmd_parts):
    """`_upstash`, but a command that could not be sent raises.

    The raised message names the command and the exception type and nothing
    else. Every other Upstash argument is a key or a value, and the values
    here include encrypted broker tokens and licence keys; the old version
    interpolated the requests exception, which carries the full URL, so a
    single SET timeout could put a token in the logs.
    """
    try:
        url = f"{_UPD_URL}/{'/'.join(_quote(str(p), safe=':') for p in cmd_parts)}"
        r = _req.get(url, headers={"Authorization": f"Bearer {_UPD_TOKEN}"}, timeout=8)
        r.raise_for_status()
        return r.json().get("result")
    except Exception as e:
        raise StoreUnavailable(
            f"upstash {cmd_parts[0]} failed: {type(e).__name__}") from e


def _upstash_post(cmd_parts):
    """Upstash REST via POST with a JSON body.

    The GET form above puts each argument in a path segment, which cannot carry
    a Lua script: the script contains slashes, quotes and newlines, and even
    percent-encoded it runs into URL length limits and proxy normalisation. The
    POST form takes the command as a JSON array and has none of those problems.
    Used only where the GET form genuinely cannot express the command.
    """
    try:
        r = _req.post(_UPD_URL, json=[str(p) for p in cmd_parts],
                      headers={"Authorization": f"Bearer {_UPD_TOKEN}"}, timeout=8)
        r.raise_for_status()
        return r.json().get("result")
    except Exception as e:
        print(f"[Redis] POST command failed {cmd_parts[0]}: {type(e).__name__}")
        return None


def _upstash_post_strict(cmd_parts):
    """`_upstash_post`, but a command that could not be sent raises.

    The POST form carries the command as a JSON array, so a command with many
    keys is not limited by URL length. Like `_upstash_strict`, the raised text
    names the command and the exception type and nothing else.
    """
    try:
        r = _req.post(_UPD_URL, json=[str(p) for p in cmd_parts],
                      headers={"Authorization": f"Bearer {_UPD_TOKEN}"}, timeout=8)
        r.raise_for_status()
        return r.json().get("result")
    except Exception as e:
        raise StoreUnavailable(
            f"upstash {cmd_parts[0]} failed: {type(e).__name__}") from e


def _eval(script, keys, args):
    """Run a Lua script server-side. None means the call itself failed.

    This is what makes compare-and-set possible at all. Without it, "renew the
    lease only if it is still mine" has to be a GET followed by a SET, and
    between those two calls the lease can expire and be taken by another
    container — which then has its lease silently overwritten by the process
    that just lost it. Two owners, no error anywhere.
    """
    if _BACKEND == "redis":
        try:
            return _r.eval(script, len(keys), *keys, *args)
        except Exception as e:
            print(f"[Redis] EVAL failed: {e}")
            return None
    return _upstash_post(["EVAL", script, len(keys), *keys, *args])


def _redis_get(key):
    if _BACKEND == "redis":
        try:
            return _r.get(key)
        except Exception as e:
            print(f"[Redis] GET failed: {e}")
            return None
    return _upstash(["GET", key])


def _redis_get_strict(key):
    """GET that tells "absent" and "could not ask" apart.

    Returns None only when the backend answered and the key is not there.
    Anything else raises StoreUnavailable — see that class for why the
    difference is worth a second function.
    """
    if _BACKEND == "redis":
        try:
            return _r.get(key)
        except Exception as e:
            raise StoreUnavailable(
                f"redis GET failed: {type(e).__name__}") from e
    return _upstash_strict(["GET", key])


def _redis_set(key, value_str):
    """Write a key. Returns True ONLY when the server confirmed the write.

    The old version returned whatever the driver handed back and callers threw
    it away, so a Redis outage looked exactly like a successful save: a licence
    key, a broker token or a risk setting would be "stored" and simply not
    exist. Every write now reports honestly and every failure is logged.
    """
    if _BACKEND == "redis":
        try:
            return bool(_r.set(key, value_str))
        except Exception as e:
            print(f"[Redis] SET failed: {type(e).__name__}")
            return False
    # POST, not the GET path form: the value would otherwise ride in the URL,
    # and a value that outgrows the edge's limit fails PERMANENTLY — it never
    # shrinks back, so every retry sends the same oversized request. Seen live
    # as `431 Request Header Fields Too Large` on evt:user:*, retried four
    # times and abandoned. This same function writes the closed-trade journal
    # (500 rows) and whole user records, where a lost write loses a trade.
    res = _upstash_post(["SET", key, value_str])
    if res is None:
        print("[Redis] SET returned no result — treating as FAILED")
        return False
    return str(res).upper() == "OK"


def claim(key, ttl_s=120):
    """Atomically claim `key` for `ttl_s` seconds. True only for the winner.

    SET NX is the one primitive that works across PROCESSES, which is the
    entire point: this service runs more than one instance during a Render
    deploy (observed live — the old instance was still ticking seven seconds
    after the new one started its loop), and both drive the same cTrader
    account. An in-process guard cannot see the other instance at all.

    Returns None — neither True nor False — when there is no shared backend or
    the backend errored, so the caller can tell "somebody else has it" from
    "I could not ask" and decide accordingly rather than reading a failure as
    a denial.
    """
    if not _USE_REDIS:
        return None
    try:
        if _BACKEND == "redis":
            got = _r.set(key, "1", nx=True, ex=int(ttl_s))
            return bool(got)
        res = _upstash(["SET", key, "1", "NX", "EX", int(ttl_s)])
        if res is None:
            return None          # command failed — unknown, not "taken"
        return str(res).upper() == "OK"
    except Exception as e:
        print(f"[Redis] claim failed: {type(e).__name__}")
        return None


def claim_value(key, value, ttl_s=120):
    """Like claim(), but records WHO won so the winner can renew it.

    claim() writes a bare "1", which is enough to answer "is this taken" but
    not "is this still mine" — and a lease that cannot be renewed by its owner
    is a lease that expires under a healthy worker. Same tri-state contract:
    True (won), False (somebody else holds it), None (could not ask).
    """
    if not _USE_REDIS:
        return None
    try:
        if _BACKEND == "redis":
            return bool(_r.set(key, str(value), nx=True, ex=int(ttl_s)))
        res = _upstash(["SET", key, str(value), "NX", "EX", int(ttl_s)])
        if res is None:
            return None          # command failed — unknown, not "taken"
        return str(res).upper() == "OK"
    except Exception as e:
        print(f"[Redis] claim_value failed: {e}")
        return None


# Compare-and-set, server-side, so ownership cannot be decided by two calls
# with a gap in the middle. These are the standard Redlock primitives.
#
# The gap was not theoretical. renew was GET-then-SET: if the lease expired
# between the two, another container could win it with SET NX and then have
# that lease silently overwritten by the SET from the process that had just
# lost it. Both processes then believe they own the user, and the loser's
# heartbeat keeps renewing a lease that is no longer its own — the exact
# double-ownership the lease exists to prevent, produced by the lease itself.
_LUA_RENEW = ("if redis.call('GET', KEYS[1]) == ARGV[1] then "
              "return redis.call('EXPIRE', KEYS[1], ARGV[2]) else return 0 end")
_LUA_RELEASE = ("if redis.call('GET', KEYS[1]) == ARGV[1] then "
                "return redis.call('DEL', KEYS[1]) else return 0 end")


def renew_claim(key, value, ttl_s=120):
    """Extend a lease we already hold. True only if `value` is still the owner.

    Atomic: the check and the extension happen in one server-side step, so
    there is no window in which the key can change hands between them.
    Returns None when the call itself failed — unknown, not lost.
    """
    if not _USE_REDIS:
        return None
    res = _eval(_LUA_RENEW, [key], [str(value), int(ttl_s)])
    if res is None:
        return None              # transport failure — caller decides
    return int(res) == 1


def release_claim(key, value):
    """Drop a lease we hold, so a replacement worker need not wait out the TTL.

    Atomic for the same reason as renew: a GET-then-DEL could delete a lease
    that another container acquired in between, handing a third process a free
    key while two others think they own it.
    """
    if not _USE_REDIS:
        return None
    res = _eval(_LUA_RELEASE, [key], [str(value)])
    if res is None:
        return None
    return int(res) == 1


# Write the durable record and drop the lease in one step, and only if this
# token still owns the lease. A worker whose TTL expired must not publish
# and must not delete the replacement's lease.
_LUA_PUBLISH = ("if redis.call('GET', KEYS[1]) == ARGV[1] then "
                "redis.call('SET', KEYS[2], ARGV[2]) "
                "redis.call('DEL', KEYS[1]) "
                "return 1 else return 0 end")


def publish_if_owner(lease_key, token, record_key, record_value):
    """Write `record_key` and delete the lease, only if `token` still owns it.

    True when this caller published. False when the lease belongs to someone
    else or is gone. None when the store could not be asked.

    One server-side step: a check, a separate SET, and a DEL can be split by
    another worker taking the lease in between.
    """
    if not _USE_REDIS:
        return None
    # A test double replaces get/set/release and leaves no Redis client.
    # The Lua path is the one that is atomic. This branch is single-threaded
    # stand-in storage, not a second distributed protocol.
    if _BACKEND == "redis" and _r is None:
        current = get_blob(lease_key)
        if current is None or str(current) != str(token):
            return False
        if not set_blob(record_key, record_value):
            return None
        release_claim(lease_key, token)
        return True
    res = _eval(_LUA_PUBLISH, [lease_key, record_key],
                [str(token), str(record_value)])
    if res is None:
        return None
    return int(res) == 1


# Grant writes several records. The lease check, the refund tombstone check,
# and those writes are one server step. A check in Python followed by a later
# SET is the race where a refund lands in between and the stale worker puts
# the licence back.
_LUA_APPLY_IF_LEASE = (
    "if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end "
    "if redis.call('EXISTS', KEYS[2]) == 1 then return 2 end "
    "local n = tonumber(ARGV[2]) "
    "local i = 3 "
    "for _ = 1, n do "
    "redis.call('SET', ARGV[i], ARGV[i + 1]) "
    "i = i + 2 "
    "end "
    "redis.call('DEL', KEYS[1]) "
    "return 1"
)

# Reversal writes the tombstone before the withdrawn licence, in the same
# step, and removes the paid record. A grant script then sees the tombstone.
_LUA_REVERSE = (
    "redis.call('SET', KEYS[1], ARGV[1]) "
    "redis.call('SET', KEYS[2], ARGV[2]) "
    "redis.call('DEL', KEYS[3]) "
    "return 1"
)


def apply_if_lease(lease_key, token, tombstone_key, pairs):
    """Write every pair only if `token` owns the lease and no tombstone exists.

    1 when the writes landed and the lease was dropped. 0 when this token
    does not own the lease. 2 when a tombstone is present. None when the
    store could not be asked. The token check and the writes are one step.
    """
    if not _USE_REDIS:
        return None
    if _BACKEND == "redis" and _r is None:
        current = get_blob(lease_key)
        if current is None or str(current) != str(token):
            return 0
        if get_blob(tombstone_key):
            return 2
        for key, value in pairs:
            if not set_blob(key, value):
                return None
        release_claim(lease_key, token)
        return 1
    argv = [str(token), str(len(pairs))]
    for key, value in pairs:
        argv.append(str(key))
        argv.append(str(value))
    res = _eval(_LUA_APPLY_IF_LEASE, [lease_key, tombstone_key], argv)
    if res is None:
        return None
    return int(res)


def commit_reversal(tombstone_key, tombstone_value, licence_key,
                    licence_value, paid_key):
    """Store the tombstone, withdraw the licence, and delete the paid record.

    True when the step landed. None when the store could not be asked.
    """
    if not _USE_REDIS:
        return None
    if _BACKEND == "redis" and _r is None:
        if not set_blob(tombstone_key, tombstone_value):
            return None
        if not set_blob(licence_key, licence_value):
            return None
        del_blob(paid_key)
        return True
    res = _eval(_LUA_REVERSE,
                [tombstone_key, licence_key, paid_key],
                [str(tombstone_value), str(licence_value)])
    if res is None:
        return None
    return int(res) == 1


def incr(key, ttl_s=60):
    """Atomically bump a counter, giving it a TTL the first time it appears.

    Returns the new count, or None when there is no shared backend or the
    command failed — same contract as claim(): the caller can tell "I counted"
    from "I could not ask", and must not read a failure as a limit breach.

    INCR is the primitive a rate limit needs: read-modify-write on a JSON blob
    loses increments whenever two of anything race, and during a Render deploy
    two instances serve the same users at once.
    """
    if not _USE_REDIS:
        return None
    try:
        if _BACKEND == "redis":
            n = _r.incr(key)
            if n == 1:
                _r.expire(key, int(ttl_s))
            return int(n)
        n = _upstash(["INCR", key])
        if n is None:
            return None
        n = int(n)
        if n == 1:
            _upstash(["EXPIRE", key, int(ttl_s)])
        return n
    except Exception as e:
        print(f"[Redis] incr failed: {e}")
        return None


def get_blob(key):
    """Raw string at `key`, or None. For data that is not a user record."""
    if not _USE_REDIS:
        return None
    return _redis_get(key)


def get_blob_strict(key):
    """`get_blob`, but an unreachable store raises instead of reading empty.

    Without a shared backend there is nothing to be unreachable, so the
    development branch still answers None — the caller's file fallback owns
    that case.
    """
    if not _USE_REDIS:
        return None
    return _redis_get_strict(key)


def get_blobs_strict(keys):
    """Raw strings for several keys in ONE round trip, aligned with `keys`.

    A missing key is None in its slot. A store that could not be asked raises
    StoreUnavailable: it is never read as "none of these exist", which is how
    a page of records used to lose rows with no sign anything was wrong. One
    MGET replaces a GET per key, in series, so a page costs one trip however
    many rows it holds. Without a shared backend there is nothing to ask and
    every slot is None, as `get_blob_strict` answers.
    """
    keys = [str(k) for k in keys]
    if not keys:
        return []
    if not _USE_REDIS:
        return [None] * len(keys)
    if _BACKEND == "redis":
        try:
            out = _r.mget(keys)
        except Exception as e:
            raise StoreUnavailable(
                f"redis MGET failed: {type(e).__name__}") from e
    else:
        out = _upstash_post_strict(["MGET", *keys])
    if not isinstance(out, (list, tuple)) or len(out) != len(keys):
        raise StoreUnavailable("MGET returned an answer that does not match the keys")
    return list(out)


def scan_keys(pattern, *, limit=100000):
    """Every key matching `pattern`, or raise if the store could not be asked.

    SCAN, never KEYS: KEYS blocks the server for the length of the keyspace,
    and this runs against production during a backup.

    It RAISES rather than returning [] when the store is unreachable. An empty
    list is "there is nothing there", which a backup would faithfully record
    as a snapshot of nothing and then happily restore over a live store. That
    is the one failure mode a backup must not have.

    `limit` is a guard, not a page size. Hitting it means the keyspace is
    larger than this was built for, which the caller has to know about rather
    than silently truncate a backup at.
    """
    if not _USE_REDIS:
        raise StoreUnavailable("no shared store to scan")
    out, cursor = [], "0"
    while True:
        if _BACKEND == "redis":
            try:
                cursor, batch = _r.scan(cursor=int(cursor), match=pattern,
                                        count=500)
                cursor = str(cursor)
            except Exception as e:
                raise StoreUnavailable(f"SCAN failed: {e}") from e
        else:
            res = _upstash_strict(["SCAN", cursor, "MATCH", pattern,
                                   "COUNT", "500"])
            if not isinstance(res, list) or len(res) != 2:
                raise StoreUnavailable(f"SCAN returned {res!r}")
            cursor, batch = str(res[0]), (res[1] or [])
        out.extend(k.decode() if isinstance(k, bytes) else str(k) for k in batch)
        if len(out) > limit:
            raise StoreUnavailable(
                f"more than {limit} keys match {pattern!r} — refusing to "
                f"truncate a backup silently")
        if cursor == "0":
            # SCAN may return the same key twice across iterations; a backup
            # that wrote one twice would be harmless but a count that is wrong
            # is not, because it is what a drill compares against.
            return sorted(set(out))


def key_type(key):
    """Redis TYPE, or None when the store could not say.

    A backup has to know whether a key is a string or a set, because the two
    are read and written by different commands and guessing wrong loses the
    value.
    """
    if not _USE_REDIS:
        return None
    if _BACKEND == "redis":
        try:
            t = _r.type(key)
            return t.decode() if isinstance(t, bytes) else str(t)
        except Exception as e:
            print(f"[Redis] TYPE failed: {e}")
            return None
    res = _upstash(["TYPE", key])
    return str(res) if res else None


def del_blob(key):
    """Remove `key`. Returns how many keys were removed, or None on failure.

    The distinction matters to the caller: 0 means the key was not there,
    which is a fact, and None means the store could not say, which is not.
    Reporting "deleted" for the second is how a record somebody asked to have
    erased stays in the store.
    """
    if not _USE_REDIS:
        return None
    if _BACKEND == "redis":
        try:
            return _r.delete(key)
        except Exception as e:
            print(f"[Redis] DEL failed: {e}")
            return None
    return _upstash(["DEL", key])


def set_blob(key, value_str, ttl_s=None):
    """Write a raw string, optionally expiring. No-op without a shared store."""
    if not _USE_REDIS:
        return None
    if not ttl_s:
        return _redis_set(key, value_str)
    if _BACKEND == "redis":
        try:
            return _r.set(key, value_str, ex=int(ttl_s))
        except Exception as e:
            print(f"[Redis] SET ex failed: {e}")
            return None
    # POST for the same reason as _redis_set: the value must not be in the URL.
    return _upstash_post(["SET", key, value_str, "EX", int(ttl_s)])


def set_blob_nx(key, value_str):
    """Write a raw string ONLY if the key does not exist. Never expires.

    The tri-state of every other NX primitive here: True (written), False
    (something is already there, and it was left alone), None (the store
    could not be asked — which is NOT "already there", and a caller that
    treats it as either outcome is guessing).

    This is `claim_value` without a lease, and the absence of the lease is the
    point. A claim is meant to expire; an audit record is meant to outlive
    every process that could have written it, so `EX` would quietly delete the
    evidence §7 of docs/LIVE_EXECUTION_SPECIFICATION.md calls non-negotiable.
    Separate from `set_blob` because that one overwrites, and a record the
    application can rewrite is not an audit record.
    """
    if not _USE_REDIS:
        return None
    try:
        if _BACKEND == "redis":
            return bool(_r.set(key, value_str, nx=True))
        # POST for the same reason as _redis_set: the value must not ride in
        # the URL, where an oversized one fails permanently.
        res = _upstash_post(["SET", key, value_str, "NX"])
        if res is None:
            return None          # command failed — unknown, not "taken"
        return str(res).upper() == "OK"
    except Exception as e:
        print(f"[Redis] set_blob_nx failed for {key}: {e}")
        return None


def _redis_sadd(key, member):
    if _BACKEND == "redis":
        try:
            return _r.sadd(key, member)
        except Exception as e:
            print(f"[Redis] SADD failed: {e}")
            return None
    return _upstash(["SADD", key, member])


def _redis_srem(key, member):
    if _BACKEND == "redis":
        try:
            return _r.srem(key, member)
        except Exception as e:
            print(f"[Redis] SREM failed: {e}")
            return None
    return _upstash(["SREM", key, member])


def _redis_smembers(key):
    if _BACKEND == "redis":
        try:
            result = _r.smembers(key)
            return list(result) if result else []
        except Exception as e:
            print(f"[Redis] SMEMBERS failed: {e}")
            return []
    result = _upstash(["SMEMBERS", key])
    return result if isinstance(result, list) else []


# ─── File helpers (local fallback) ────────────────────────
def _path(user_id):
    os.makedirs(_DIR, exist_ok=True)
    return os.path.join(_DIR, f"{user_id}.json")


# ─── Public API ───────────────────────────────────────────
def load(user_id):
    user_id = str(user_id)
    if _USE_REDIS:
        raw = _redis_get(f"{_NS}:user:{user_id}")
        if raw:
            try:
                return _decrypt_sensitive(json.loads(raw))
            except Exception:
                pass
        return {}
    raw = _raw_user_record(user_id)
    return _decrypt_sensitive(raw) if raw else {}


class PersistenceError(RuntimeError):
    """A write that was asked to be certain, and was not."""


class ConflictError(RuntimeError):
    """Somebody else changed this record since it was read."""


# One user record is TWO Redis keys — the record itself and its membership of
# the active set — and they were written by two separate calls. A failure
# between them left the account in a state neither half describes: a record
# that says active with the set saying otherwise (the watchdog never restarts
# it) or the reverse (a revoked client keeps getting a loop). This does both,
# plus the version bump, in one server-side step.
#
# The version is a separate integer key rather than a field inside the JSON,
# because checking a field would mean parsing JSON inside Lua — cjson exists
# but its availability across Redis and Upstash is one more thing that has to
# be true for a credential write to land, and this needs no dependencies.
#
# Returns the new version, or -1 for a version mismatch (CONFLICT).
_LUA_SAVE_USER = """
local expected = ARGV[4]
if expected ~= '' then
  local cur = redis.call('GET', KEYS[3])
  if cur == false then cur = '0' end
  if cur ~= expected then return -1 end
end
redis.call('SET', KEYS[1], ARGV[1])
if ARGV[3] == '1' then
  redis.call('SADD', KEYS[2], ARGV[2])
else
  redis.call('SREM', KEYS[2], ARGV[2])
end
return redis.call('INCR', KEYS[3])
"""


def _vkey(user_id):
    return f"{_NS}:uver:{user_id}"


def version(user_id):
    """The record's current version, 0 when it has never been written."""
    if not _USE_REDIS:
        return int((_raw_user_record(user_id) or {}).get("_v") or 0)
    raw = _redis_get(_vkey(str(user_id)))
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def save(user_id, data, strict=False, expect_version=None):
    """Persist a user record. Returns True only if the write actually landed.

    This used to return None unconditionally: `_redis_set`'s result was
    discarded, so a Redis outage was indistinguishable from a successful save.
    A licence minted during an outage, a broker token stored right after OAuth,
    a client turning risk down before the weekend — all of them would report
    success and be gone.

    `strict=True` raises instead of returning False. Use it wherever losing the
    write is worse than failing the operation: money, credentials, entitlement.
    The default stays non-raising because most callers are loop bookkeeping,
    and turning a Redis blip into an unhandled exception inside the trading
    loop trades a silent bug for a louder one.

    `expect_version` turns this into a compare-and-set. Pass the version read
    alongside the record and the write only lands if nobody changed it since;
    a mismatch raises ConflictError rather than overwriting. Without it the
    load/modify/save pattern silently loses whichever writer finished first —
    two operators adjusting risk, or a client tapping a button while the loop
    writes bookkeeping, and one of the changes is simply gone.
    """
    user_id = str(user_id)
    stored = _encrypt_sensitive(data)
    if _USE_REDIS:
        # Record, active-set membership and version in ONE step. Written as
        # three calls, a failure between them left the two halves disagreeing.
        res = _eval(_LUA_SAVE_USER,
                    [f"{_NS}:user:{user_id}", _ACTIVE_SET, _vkey(user_id)],
                    [json.dumps(stored), user_id,
                     "1" if data.get("active") else "0",
                     "" if expect_version is None else str(int(expect_version))])
        if res is None:
            print(f"[Store] WRITE LOST for user {user_id} — Redis did not "
                  f"confirm the save")
            if strict:
                raise PersistenceError(f"could not persist user {user_id}")
            return False
        if int(res) == -1:
            print(f"[Store] CONFLICT on user {user_id} — the record changed "
                  f"since it was read (expected v{expect_version})")
            raise ConflictError(
                f"user {user_id} changed since it was read "
                f"(expected v{expect_version}, now v{version(user_id)})")
        return True
    try:
        if expect_version is not None:
            cur = int((_raw_user_record(user_id) or {}).get("_v") or 0)
            if cur != int(expect_version):
                raise ConflictError(
                    f"user {user_id} changed since it was read "
                    f"(expected v{expect_version}, now v{cur})")
        stored["_v"] = int((_raw_user_record(user_id) or {}).get("_v") or 0) + 1
        with open(_path(user_id), "w") as f:
            json.dump(stored, f, indent=2)
        return True
    except ConflictError:
        raise
    except Exception as e:
        print(f"[Store] WRITE LOST for user {user_id}: {e}")
        if strict:
            raise PersistenceError(f"could not persist user {user_id}: {e}")
        return False


# Fields where a lost update is a correctness or safety problem rather than a
# stale number: entitlement, credentials, and the live/paper switch. A write
# touching any of these goes through the compare-and-set path automatically,
# so a caller cannot lose one by forgetting to ask.
CRITICAL_FIELDS = {
    "license_key", "active", "paper",
    "ctrader_access_token", "ctrader_refresh_token", "ctrader_account_id",
    "ctrader_env", "ctrader_accounts", "broker",
    "risk", "max_dd_pct", "max_daily_loss_pct", "maxpos", "max_total_risk",
    "automation", "copilot", "loss_streak",
    # The record of a live position across a restart. It was written with a
    # plain load-merge-save, so a concurrent write to ANY unrelated field
    # (a platform command touching watchlist, asset_class, ...) could clobber
    # it back to the pre-trade value with no error. Restart recovery then read
    # a stale "flat" snapshot, skipped reconciliation, and the real P&L was
    # booked as a deposit/withdrawal — invisible to the drawdown guards. That
    # is the "balance drop nobody could explain" bug, reopened through the one
    # field the allowlist forgot.
    "open_position_snapshot",
}

# Concurrent writers are rare and the window is milliseconds, so a handful of
# retries resolves essentially all real contention. Failing after that is
# deliberate: at some point "somebody keeps changing this" is the answer, and
# looping forever would hide it.
_CAS_RETRIES = 5


def update(user_id, updates, strict=False, expect_version=None):
    """Merge `updates` into the record.

    A plain load/modify/save races: two writers both read v1, both write v2,
    and the first writer's change is gone with nothing reporting it. When the
    update touches a CRITICAL_FIELD this re-reads and retries under
    compare-and-set, so a concurrent write is merged rather than lost.

    `expect_version` forces the check for any field and does NOT retry — the
    caller has decided what it expected, so a mismatch is theirs to handle.
    """
    if expect_version is not None:
        d = load(user_id)
        d.update(updates)
        return save(user_id, d, strict=strict, expect_version=expect_version)

    if not (set(updates or {}) & CRITICAL_FIELDS) or not _USE_REDIS:
        d = load(user_id)
        d.update(updates)
        return save(user_id, d, strict=strict)

    last = None
    for _attempt in range(_CAS_RETRIES):
        v = version(user_id)
        d = load(user_id)
        d.update(updates)
        try:
            return save(user_id, d, strict=strict, expect_version=v)
        except ConflictError as e:
            last = e                      # somebody else won; re-read and redo
    print(f"[Store] gave up after {_CAS_RETRIES} conflicts on user {user_id}")
    if strict:
        raise last or ConflictError(f"user {user_id} is being written concurrently")
    return False


def clear_trades(user_id):
    """Wipe the closed-trade journal."""
    user_id = str(user_id)
    if _USE_REDIS:
        try:
            _redis_set(f"{_NS}:trades:{user_id}", "[]")
        except Exception as e:
            print(f"[Store] clear_trades redis failed: {e}")
        return
    try:
        with open(_path(user_id) + ".trades", "w") as f:
            f.write("[]")
    except Exception as e:
        print(f"[Store] clear_trades failed: {e}")


# The journal gets the same compare-and-set the user record has, for the same
# reason and against a documented pair of writers: the trading loop appends a
# closed trade, and an operator runs mark_journal_artefacts.py or
# purge_bad_trades.py against a live account. Both read the whole list, change
# it, and write it back. Whichever lands second wins outright and the other
# row is gone — no error, no log line, nothing to notice.
#
# That is the same damage as the -$27,052 report, reached by losing a row
# instead of trusting a bad one, and the journal is the one record a client
# cannot reconstruct: the tax export reads it.
#
# Version lives in its own integer key, mirroring _LUA_SAVE_USER, so no JSON is
# parsed inside Lua and the journal's version is independent of the record's.
_LUA_SAVE_TRADES = """
local expected = ARGV[2]
if expected ~= '' then
  local cur = redis.call('GET', KEYS[2])
  if cur == false then cur = '0' end
  if cur ~= expected then return -1 end
end
redis.call('SET', KEYS[1], ARGV[1])
return redis.call('INCR', KEYS[2])
"""


def _tvkey(user_id):
    return f"{_NS}:tver:{user_id}"


def trades_version(user_id):
    """The journal's current version, 0 when it has never been written."""
    if not _USE_REDIS:
        return 0
    try:
        return int(_redis_get(_tvkey(str(user_id))))
    except (TypeError, ValueError):
        return 0


class TradeJournalConflict(Exception):
    """The journal changed between the read and the write."""


def save_trades(user_id, trades, expect_version=None):
    """Replace the whole closed-trade journal.

    Used by the backfill and by the artefact migration. Everything in the
    running platform appends, because a journal is append-only in spirit: it is
    the one record a client cannot reconstruct, and the tax export reads it.

    The write is refused rather than half-done if the payload is not a list.
    Same 500-row bound as append_trade, applied from the END so a rewrite can
    never quietly drop the newest trades.

    Returns True only when the write is confirmed. It used to return None
    whatever happened, so a caller asking "did that save?" got a falsy answer
    on success and could only either ignore the result or report a failure that
    had not occurred. That matters more since Upstash writes of a large journal
    were failing outright with 431.
    """
    user_id = str(user_id)
    if not isinstance(trades, list):
        raise TypeError("save_trades expects a list of trade records")
    payload = json.dumps(trades[-500:])
    if _USE_REDIS:
        # expect_version=None keeps the old last-writer-wins behaviour, so the
        # backfill and the migrations that pass nothing are unchanged. Only a
        # caller that read a version is held to it.
        res = _eval(_LUA_SAVE_TRADES,
                    [f"{_NS}:trades:{user_id}", _tvkey(user_id)],
                    [payload, "" if expect_version is None
                     else str(int(expect_version))])
        if res is None:
            return False
        try:
            ok = int(res) != -1
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise TradeJournalConflict(
                f"journal for {user_id} changed since it was read "
                f"(expected v{expect_version}, now v{trades_version(user_id)})")
        return True
    try:
        with open(_path(user_id) + ".trades", "w") as f:
            f.write(payload)
        return True
    except Exception as e:
        print(f"[Store] save_trades failed for {user_id}: {e}")
        return False


def append_trade(user_id, record):
    """Append a closed-trade record to the user's tax journal (keeps last 500)."""
    user_id = str(user_id)
    if _USE_REDIS:
        # An append RETRIES a conflict rather than reporting it. A lost row is
        # the failure being prevented, and the caller is the trading loop
        # booking a trade that already happened at the broker — there is no
        # useful thing for it to do with a refusal, and the record cannot be
        # produced again.
        for _attempt in range(5):
            v = trades_version(user_id)
            # RAW on purpose. A filtering read would drop every marked row on
            # the next closed trade, deleting the evidence the mark exists to
            # preserve.
            trades = load_trades(user_id, include_artefacts=True)
            trades.append(record)
            try:
                if save_trades(user_id, trades, expect_version=v):
                    return
            except TradeJournalConflict:
                continue  # somebody else wrote; re-read and re-apply
        print(f"[Store] append_trade for {user_id} lost 5 races — "
              f"writing without a version check rather than dropping the trade")
        save_trades(user_id, trades)
        return
    trades = load_trades(user_id, include_artefacts=True)
    trades.append(record)
    try:
        with open(_path(user_id) + ".trades", "w") as f:
            f.write(json.dumps(trades[-500:]))
    except Exception as e:
        print(f"[Store] append_trade failed: {e}")


ARTEFACT_FIELD = "artefact"


def is_artefact(row) -> bool:
    """True when a row is marked as not being one of this account's trades.

    The mark is a non-empty REASON, never a bare flag: a row excluded from a
    client's totals has to say on what grounds. An empty string or a null is
    not a verdict and does not exclude anything.
    """
    try:
        return bool(str(row.get(ARTEFACT_FIELD) or "").strip())
    except AttributeError:
        return False


def load_trades(user_id, include_artefacts=False):
    """Load the user's closed-trade journal, or [] if none.

    Rows marked as artefacts are excluded BY DEFAULT. A backfill once wrote
    five rows from a different (470k) account into a 3k account's journal, and
    every total built on this list — /report's net P&L, win rate, profit
    factor, drawdown — stated them as the client's own results.

    The default is the safe one because sixteen call sites read this, and the
    seventeenth would not remember to filter.

    `include_artefacts=True` returns the journal exactly as stored. Two callers
    need it and both would otherwise destroy data: append_trade re-reads,
    appends and writes the whole list back, so a filtering read would delete
    every marked row on the next closed trade; and a backup that silently drops
    rows is not a backup.
    """
    user_id = str(user_id)
    if _USE_REDIS:
        raw = _redis_get(f"{_NS}:trades:{user_id}")
    else:
        try:
            raw = open(_path(user_id) + ".trades").read()
        except Exception:
            raw = None
    if raw:
        try:
            rows = json.loads(raw)
            if include_artefacts:
                return rows
            return [t for t in rows if not is_artefact(t)]
        except Exception:
            pass
    return []


def all_active():
    """Return list of user_ids that have active=True."""
    if _USE_REDIS:
        return _redis_smembers(_ACTIVE_SET)
    if not os.path.isdir(_DIR):
        return []
    result = []
    for fname in os.listdir(_DIR):
        if fname.endswith(".json"):
            uid = fname[:-5]
            d = load(uid)
            if d.get("active"):
                result.append(uid)
    return result
