"""Tenant and membership resolution for broker administration.

Tenant identity comes only from the authenticated user's membership.  Branding
is deliberately unrelated: a Host header or a brand query parameter may change
appearance, never authorization.

Memberships are stored in the platform namespace until the database migration
is applied.  A user with no membership is an existing user and belongs to the
default client tenant.  An explicit inactive membership is a refusal, not a
reason to fall back to that default.
"""

import re

from apex import user_store
from apex.platform import store

DEFAULT_TENANT_ID = "default"
CLIENT = "client"
BROKER_ADMIN = "broker_admin"
ROLES = frozenset((CLIENT, BROKER_ADMIN))
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


class TenantAccessError(PermissionError):
    """The caller has no unambiguous active tenant membership."""


class TenantDataError(RuntimeError):
    """Tenant data could not be read safely."""


def _ns():
    return store._ns()


def tenant_key(tenant_id):
    return f"{_ns()}:a4t:tenant:{_clean_id(tenant_id)}"


def membership_key(tenant_id, user_id):
    return f"{_ns()}:a4t:membership:{_clean_id(tenant_id)}:{_clean_user(user_id)}"


def _clean_id(value):
    value = str(value or "")
    if not _SAFE_ID.fullmatch(value):
        raise ValueError("invalid tenant id")
    return value


def _clean_user(value):
    value = str(value or "")
    if not value or len(value) > 256 or ":" in value or "/" in value:
        raise ValueError("invalid user id")
    return value


def _read(key):
    try:
        value = store._read_strict(key)
    except Exception as exc:  # noqa: BLE001
        raise TenantDataError("tenant membership could not be read") from exc
    if value is not None and not isinstance(value, dict):
        raise TenantDataError("tenant membership is unreadable")
    return value


def _keys(prefix):
    try:
        return [str(k) for k in store.all_keys() if str(k).startswith(prefix)]
    except Exception as exc:  # noqa: BLE001
        raise TenantDataError("tenant memberships could not be listed") from exc


def _membership_rows_for_user(user_id):
    prefix = f"{_ns()}:a4t:membership:"
    suffix = f":{_clean_user(user_id)}"
    rows = []
    for key in _keys(prefix):
        if not key.endswith(suffix):
            continue
        middle = key[len(prefix):-len(suffix)]
        if not middle:
            continue
        row = _read(key)
        if row is None:
            continue
        if row.get("userId") not in (None, str(user_id)):
            raise TenantDataError("membership identity does not match its key")
        row = dict(row, tenantId=row.get("tenantId") or middle)
        if row["tenantId"] != middle:
            raise TenantDataError("membership tenant does not match its key")
        rows.append(row)
    return rows


def _tenant(tenant_id):
    if tenant_id == DEFAULT_TENANT_ID:
        return {"id": DEFAULT_TENANT_ID, "default": True, "active": True}
    row = _read(tenant_key(tenant_id))
    if not row or row.get("id", tenant_id) != tenant_id or row.get("active") is False:
        raise TenantAccessError("this tenant is not available")
    return dict(row, id=tenant_id)


def membership_for(user_id):
    """Return the caller's membership, or the implicit default client membership."""
    rows = _membership_rows_for_user(user_id)
    if not rows:
        return {"tenantId": DEFAULT_TENANT_ID, "userId": str(user_id),
                "role": CLIENT, "active": True, "implicit": True}
    active = [r for r in rows if r.get("active") is True]
    if len(active) != 1:
        raise TenantAccessError("this account has no single active tenant membership")
    role = active[0].get("role")
    if role not in ROLES:
        raise TenantDataError("membership role is unreadable")
    _tenant(active[0]["tenantId"])
    return active[0]


def admin_membership(user_id):
    membership = membership_for(user_id)
    if membership.get("role") != BROKER_ADMIN:
        raise TenantAccessError("this action is limited to broker administrators")
    if membership.get("tenantId") == DEFAULT_TENANT_ID:
        raise TenantAccessError("the default tenant cannot have a broker administrator")
    return membership


def _user_ids():
    """List existing user ids for the implicit default tenant, without exposing them."""
    prefix = f"{user_store._NS}:user:"
    if user_store._USE_REDIS:
        keys = user_store.scan_keys(prefix + "*")
        return [str(k)[len(prefix):] for k in keys if str(k).startswith(prefix)]
    import os
    try:
        names = os.listdir(user_store._DIR)
    except OSError as exc:
        raise TenantDataError("default tenant members could not be listed") from exc
    return [name[:-5] for name in names if name.endswith(".json")]


def member_ids(tenant_id):
    """Active client ids in a tenant, for server-side aggregation only."""
    tenant_id = _clean_id(tenant_id)
    if tenant_id == DEFAULT_TENANT_ID:
        explicit = {}
        for key in _keys(f"{_ns()}:a4t:membership:{DEFAULT_TENANT_ID}:"):
            row = _read(key)
            if row and row.get("userId"):
                explicit[str(row["userId"])] = row
        return [uid for uid in _user_ids()
                if explicit.get(uid, {"active": True, "role": CLIENT}).get("active") is True
                and explicit.get(uid, {"active": True, "role": CLIENT}).get("role") == CLIENT]
    rows = []
    for key in _keys(f"{_ns()}:a4t:membership:{tenant_id}:"):
        row = _read(key)
        if row and row.get("active") is True and row.get("role") == CLIENT:
            rows.append(str(row.get("userId") or key.rsplit(":", 1)[-1]))
    return sorted(set(rows))


def put_tenant(tenant_id, *, name, default=False, active=True):
    """Migration/admin helper; there is intentionally no browser route for this."""
    tenant_id = _clean_id(tenant_id)
    if tenant_id == DEFAULT_TENANT_ID and not default:
        raise ValueError("the default tenant id is reserved")
    store._write_strict(tenant_key(tenant_id),
                        {"id": tenant_id, "name": str(name),
                         "default": bool(default), "active": bool(active)})


def put_membership(tenant_id, user_id, *, role=CLIENT, active=True):
    """Migration/admin helper; broker-admin assignment is never self-service."""
    tenant_id, user_id = _clean_id(tenant_id), _clean_user(user_id)
    if role not in ROLES or (tenant_id == DEFAULT_TENANT_ID and role == BROKER_ADMIN):
        raise ValueError("invalid broker membership role")
    _tenant(tenant_id)
    store._write_strict(membership_key(tenant_id, user_id),
                        {"tenantId": tenant_id, "userId": user_id,
                         "role": role, "active": bool(active)})
