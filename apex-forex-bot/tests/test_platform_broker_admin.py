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
          got[0] == 200 and got[1]["demo"]["lots"] == 2.0)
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

    print("\n[2] totals and unavailable data")
    with patch.object(tenancy, "admin_membership", return_value=ADMIN), \
            patch.object(tenancy, "member_ids", return_value=["client-a"]), \
            patch.object(broker_admin.admin_audit, "record_admin_read"), \
            patch.object(broker_admin, "time_now", return_value=1_704_240_000):
        got = broker_admin.metrics("admin-a", month="2024-01",
                                   now=1_704_240_000, deals_reader=deals)
    check("demo notional is converted to USD", got["demo"]["volumeUsd"] == 220000.0)
    check("lots use the symbol contract size", got["demo"]["lots"] == 2.0)
    check("live totals stay separate", got["live"]["volumeUsd"] == 4000.0
          and got["live"]["lots"] == 0.02)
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

    print("\n[3] audit and default tenant safety")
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
