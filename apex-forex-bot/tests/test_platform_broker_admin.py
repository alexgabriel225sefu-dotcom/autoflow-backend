"""Server-side broker-admin tenant and aggregate contracts.

Run with: python3 tests/test_platform_broker_admin.py
"""

import os
import sys
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from apex.platform import broker_admin, tenancy  # noqa: E402
from apex.platform import api, identity  # noqa: E402


FAILS = []


def check(name, condition):
    print(f"  {'ok  ' if condition else 'FAIL'} {name}")
    if not condition:
        FAILS.append(name)


ADMIN = {"tenantId": "tenant-a", "role": tenancy.BROKER_ADMIN, "active": True}


def deals(user_id, *, days, expected_mode):
    del days
    rows = {
        ("client-a", "demo"): [{"symbol": "EURUSD", "units": 200000,
                                 "contractSize": 100000, "entry": 1.10,
                                 "closedAt": 1_704_240_000}],
        ("client-a", "live"): [{"symbol": "XAUUSD", "units": 2,
                                 "contractSize": 100, "entry": 2000,
                                 "closedAt": 1_704_240_000}],
    }
    return {"status": "ok", "mode": expected_mode,
            "deals": rows.get((user_id, expected_mode), [])}


def main():
    print("\n[1] tenant isolation and access")
    with patch.object(tenancy, "admin_membership", return_value=ADMIN), \
            patch.object(tenancy, "member_ids", return_value=["client-a"]), \
            patch.object(broker_admin.admin_audit, "record_admin_read"), \
            patch.object(broker_admin, "time_now", return_value=1_704_240_000):
        got = broker_admin.handle("GET", "admin/broker/metrics",
                                  type("P", (), {"user_id": "admin-a"})(),
                                  {"month": "2024-01", "tenantId": "tenant-b"},
                                  deals_reader=deals)
    check("a forged tenant id cannot change the server membership scope",
          got[0] == 200 and got[1]["demo"] == "unavailable"
          and got[1]["live"] == "unavailable")
    check("responses contain totals, not client identifiers",
          "client-a" not in str(got[1]) and "tenant-a" not in str(got[1]))

    with patch.object(tenancy, "admin_membership",
                      side_effect=tenancy.TenantAccessError("forbidden")):
        refused = broker_admin.handle("GET", "admin/broker/metrics",
                                      type("P", (), {"user_id": "client"})(),
                                      {"month": "2024-01"}, deals_reader=deals)
    check("normal client is refused", refused[0] == 403)

    with patch.object(tenancy, "admin_membership",
                      side_effect=tenancy.TenantAccessError("removed")):
        refused = broker_admin.handle("GET", "admin/broker/metrics",
                                      type("P", (), {"user_id": "removed"})(),
                                      {"month": "2024-01"}, deals_reader=deals)
    check("removed membership is refused immediately", refused[0] == 403)

    with patch.object(api, "_authenticate",
                      side_effect=identity.AuthFailed("signed out")):
        anonymous = api.handle("GET", "/api/v1/admin/broker/metrics",
                               headers={}, client_key="test")
    check("signed-out visitor is refused", anonymous[0] == 401)

    print("\n[2] endpoint does not read brokers before stored totals")
    broker_calls = []

    def should_not_call(*args, **kwargs):
        broker_calls.append((args, kwargs))
        raise AssertionError("the request endpoint must not read a broker")

    with patch.object(tenancy, "admin_membership", return_value=ADMIN), \
            patch.object(tenancy, "member_ids", return_value=["client-a"]), \
            patch.object(broker_admin.admin_audit, "record_admin_read"):
        pending = broker_admin.handle(
            "GET", "admin/broker/metrics",
            type("P", (), {"user_id": "admin-a"})(), {"month": "2024-01"},
            deals_reader=should_not_call)
    check("volume and lots stay unavailable until stored totals exist",
          pending[0] == 200 and pending[1]["demo"] == "unavailable"
          and pending[1]["live"] == "unavailable")
    check("the endpoint does not read every client broker", not broker_calls)

    print("\n[3] calculation contracts")
    exact = {"EURUSD.m": 100000, "EURUSD": 1000}
    exact_row = {"symbol": "EURUSD.m", "units": 100000, "entry": 1.1,
                 "closedAt": 1_704_240_000, "contractSizes": exact}
    exact_total = broker_admin.calculate_deals([exact_row])
    check("contract size lookup keeps the exact broker suffix",
          exact_total["lots"] == 1.0 and exact_total["volumeUsd"] == 110000.0)
    check("a normalized-only contract size is not accepted",
          broker_admin.calculate_deals(
              [{**exact_row, "contractSizes": {"EURUSD": 100000}}]
          ) == "unavailable")
    check("a missing closedAt makes the result unavailable",
          broker_admin.calculate_deals(
              [{k: v for k, v in exact_row.items() if k != "closedAt"}]
          ) == "unavailable")
    check("no account in the requested mode is not applicable",
          broker_admin.mode_total("live", account_mode="demo",
                                  read_status="env_mismatch", rows=[])
          == "not_applicable")
    check("an account read with no trades is zero",
          broker_admin.mode_total("demo", account_mode="demo",
                                  read_status="ok", rows=[])["volumeUsd"] == 0)
    check("a failed account read is unavailable",
          broker_admin.mode_total("demo", account_mode="demo",
                                  read_status="unavailable", rows=[])
          == "unavailable")
    partial = broker_admin.combine_totals([
        {"status": "ok", "volumeUsd": 100, "lots": 1},
        "unavailable",
    ])
    check("partial totals include included and missing clients",
          partial["status"] == "partial" and partial["clientsIncluded"] == 1
          and partial["clientsMissing"] == 1)
    closes = broker_admin.collect_closes(
        [{"dealId": "a", "positionId": "p", "units": 1},
         {"dealId": "a", "positionId": "p", "units": 1},
         {"dealId": "b", "positionId": "p", "units": 0.5}],
        seen_ids={"old"})
    check("collection is read-only and deduplicates deal ids without merging partials",
          len(closes) == 2 and [row["dealId"] for row in closes] == ["a", "b"])

    print("\n[4] totals and unavailable data")
    with patch.object(tenancy, "admin_membership", return_value=ADMIN), \
            patch.object(tenancy, "member_ids", return_value=["client-a"]), \
            patch.object(broker_admin.admin_audit, "record_admin_read"), \
            patch.object(broker_admin, "time_now", return_value=1_704_240_000):
        got = broker_admin.metrics("admin-a", month="2024-01",
                                   now=1_704_240_000, deals_reader=deals)
    check("request-time broker data remains disabled",
          got["demo"] == "unavailable" and got["live"] == "unavailable")
    check("active clients is a total", got["activeClients"] == 1)

    def missing_size(user_id, *, days, expected_mode):
        del user_id, days
        return {"status": "ok", "mode": expected_mode,
                "deals": [{"symbol": "EURUSD", "units": 100000,
                            "entry": 1.1, "closedAt": 1_704_240_000}]}

    with patch.object(tenancy, "admin_membership", return_value=ADMIN), \
            patch.object(tenancy, "member_ids", return_value=["client-a"]), \
            patch.object(broker_admin.admin_audit, "record_admin_read"):
        missing = broker_admin.metrics("admin-a", month="2024-01",
                                       now=1_704_240_000,
                                       deals_reader=missing_size)
    check("missing contract size is unavailable, never zero",
          missing["demo"] == "unavailable")

    def provider_down(*args, **kwargs):
        raise RuntimeError("broker unavailable")

    with patch.object(tenancy, "admin_membership", return_value=ADMIN), \
            patch.object(tenancy, "member_ids", return_value=["client-a"]), \
            patch.object(broker_admin.admin_audit, "record_admin_read"):
        down = broker_admin.metrics("admin-a", month="2024-01",
                                    now=1_704_240_000,
                                    deals_reader=provider_down)
    check("broker read failure is unavailable, never zero",
          down["demo"] == "unavailable" and down["live"] == "unavailable")

    print("\n[5] audit and default tenant safety")
    called = []

    def should_not_read(*args, **kwargs):
        called.append(True)
        return deals(*args, **kwargs)

    with patch.object(tenancy, "admin_membership", return_value=ADMIN), \
            patch.object(tenancy, "member_ids", return_value=["client-a"]), \
            patch.object(broker_admin.admin_audit, "record_admin_read",
                         side_effect=RuntimeError("audit down")):
        failed_audit = broker_admin.handle(
            "GET", "admin/broker/metrics",
            type("P", (), {"user_id": "admin-a"})(), {"month": "2024-01"},
            deals_reader=should_not_read)
    check("audit failure refuses the read", failed_audit[0] == 503
          and failed_audit[1]["error"]["code"] == "AUDIT_UNAVAILABLE")
    check("broker data is not read after audit failure", not called)
    try:
        tenancy.admin_membership("existing-user")
    except Exception:
        pass
    check("the default tenant cannot assign broker-admin", end_default_admin_test())

    print("\n[6] stored membership isolation")
    tenancy.put_tenant("stored-a", name="A")
    tenancy.put_tenant("stored-b", name="B")
    tenancy.put_membership("stored-a", "admin-a", role=tenancy.BROKER_ADMIN)
    tenancy.put_membership("stored-a", "client-a", role=tenancy.CLIENT)
    tenancy.put_membership("stored-b", "client-b", role=tenancy.CLIENT)
    check("stored admin resolves only tenant A",
          tenancy.admin_membership("admin-a")["tenantId"] == "stored-a")
    tenancy.put_membership("stored-a", "removed-admin",
                           role=tenancy.BROKER_ADMIN, active=False)
    try:
        tenancy.admin_membership("removed-admin")
    except tenancy.TenantAccessError:
        removed = True
    else:
        removed = False
    check("removed stored admin loses access", removed)
    tenancy.put_membership("stored-b", "admin-a", role=tenancy.BROKER_ADMIN)
    try:
        tenancy.admin_membership("admin-a")
    except tenancy.TenantAccessError:
        ambiguous = True
    else:
        ambiguous = False
    check("an admin of two tenants is refused as ambiguous", ambiguous)

    print(f"\n{'ALL PASSED' if not FAILS else f'FAILED ({len(FAILS)}): {FAILS}'}")
    return 1 if FAILS else 0


def end_default_admin_test():
    with patch.object(tenancy, "_membership_rows_for_user", return_value=[]):
        try:
            tenancy.admin_membership("existing-user")
        except tenancy.TenantAccessError:
            return True
    return False


if __name__ == "__main__":
    raise SystemExit(main())
