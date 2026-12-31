"""Tenant-scoped broker-admin aggregates.

This first server slice deliberately has no client list and no trading control.
It returns totals only.  Volume comes from broker closing-deal history, never
from the client trade journal: the journal has no size field.  A deal must
carry an explicit per-symbol ``contractSize`` (or a broker-provided symbol map)
before lots can be calculated.  A missing contract size, price, or USD FX rate
makes that broker/month unavailable rather than a guessed zero.
"""

import math
from datetime import datetime, timezone

from apex.platform import admin_audit, broker_read, tenancy

MODES = ("demo", "live")


class BrokerAdminError(Exception):
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, int(status)
        super().__init__(message)


def _month(value, *, now=None):
    text = str(value or "")
    if not text:
        stamp = datetime.fromtimestamp(time_now() if now is None else now,
                                      timezone.utc)
        return stamp.strftime("%Y-%m")
    try:
        parsed = datetime.strptime(text, "%Y-%m")
    except ValueError as exc:
        raise BrokerAdminError("BAD_MONTH", "month must be YYYY-MM") from exc
    if parsed.strftime("%Y-%m") != text:
        raise BrokerAdminError("BAD_MONTH", "month must be YYYY-MM")
    return text


def time_now():
    import time
    return time.time()


def _bounds(month, *, now=None):
    start = datetime.strptime(month, "%Y-%m").replace(tzinfo=timezone.utc)
    current = datetime.fromtimestamp(time_now() if now is None else now,
                                     timezone.utc).replace(day=1, hour=0,
                                                           minute=0, second=0,
                                                           microsecond=0)
    if start > current:
        raise BrokerAdminError("BAD_MONTH", "future months are not available")
    end_month = start.month + 1
    end_year = start.year + (end_month - 1) // 12
    end_month = (end_month - 1) % 12 + 1
    end = start.replace(year=end_year, month=end_month)
    return start.timestamp(), end.timestamp()


def _finite(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _contract_size(deal, symbols):
    raw = deal.get("contractSize", deal.get("contract_size"))
    if raw is None and isinstance(symbols, dict):
        raw = symbols.get(str(deal.get("symbol") or ""))
    value = _finite(raw)
    return value if value and value > 0 else None


def _deal_size(deal, symbols):
    contract = _contract_size(deal, symbols)
    units = _finite(deal.get("units"))
    lots = _finite(deal.get("lots"))
    if contract is None:
        return None
    if lots is None and units is not None:
        lots = units / contract
    elif units is None and lots is not None:
        units = lots * contract
    if units is None or lots is None or units <= 0 or lots <= 0:
        return None
    return units, lots


def _notional_usd(deal, units):
    symbol = str(deal.get("symbol") or "").upper().replace("/", "").replace("_", "")
    price = _finite(deal.get("entry", deal.get("entryPrice")))
    if not symbol or price is None or price <= 0 or len(symbol) < 6:
        return None
    if symbol.startswith("USD"):
        return units
    if symbol.endswith("USD"):
        return units * price
    rate = _finite(deal.get("quoteUsdRate", deal.get("usdRate")))
    if rate is None or rate <= 0:
        return None
    return units * price * rate


def _aggregate(rows):
    volume_usd = 0.0
    lots = 0.0
    for deal in rows:
        if not isinstance(deal, dict):
            return None
        size = _deal_size(deal, deal.get("contractSizes"))
        if size is None:
            return None
        units, deal_lots = size
        notional = _notional_usd(deal, units)
        if notional is None:
            return None
        volume_usd += notional
        lots += deal_lots
    return {"volumeUsd": round(volume_usd, 2), "lots": round(lots, 8)}


def _read_deals(user_id, start, end, mode, reader):
    days = max(1, int(math.ceil((time_now() - start) / 86400.0)) + 1)
    try:
        got = reader(user_id, days=days, expected_mode=mode)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(got, dict) or got.get("status") != broker_read.OK:
        return None
    if got.get("mode") != mode:
        return None
    rows = []
    for deal in got.get("deals") or ():
        closed = _finite(deal.get("closedAt")) if isinstance(deal, dict) else None
        if closed is not None and start <= closed < end:
            rows.append(deal)
    return rows


def metrics(user_id, *, month=None, now=None, deals_reader=None):
    """Return tenant totals only; callers must already be broker admins."""
    membership = tenancy.admin_membership(user_id)
    current = time_now() if now is None else now
    month = _month(month, now=current)
    start, end = _bounds(month, now=current)
    try:
        admin_audit.record_admin_read(actor_user_id=user_id,
                                      tenant_id=membership["tenantId"],
                                      route="admin/broker/metrics", month=month)
    except Exception as exc:  # noqa: BLE001
        raise BrokerAdminError("AUDIT_UNAVAILABLE",
                               "the admin read could not be audited", 503) from exc
    reader = deals_reader or broker_read.deals
    member_ids = tenancy.member_ids(membership["tenantId"])
    active = len(member_ids)
    out = {"month": month, "activeClients": active}
    for mode in MODES:
        total_rows = []
        for member_id in member_ids:
            rows = _read_deals(member_id, start, end, mode, reader)
            if rows is None:
                out[mode] = "unavailable"
                break
            total_rows.extend(rows)
        else:
            aggregate = _aggregate(total_rows)
            out[mode] = aggregate if aggregate is not None else "unavailable"
    return out


def handle(method, route, principal, query=None, *, deals_reader=None):
    if method != "GET":
        return 405, {"ok": False, "error": {"code": "METHOD_NOT_ALLOWED",
                                                "message": "GET is required"}}
    if route != "admin/broker/metrics":
        return 404, {"ok": False, "error": {"code": "NOT_FOUND",
                                             "message": "no such broker-admin endpoint"}}
    try:
        body = metrics(principal.user_id, month=(query or {}).get("month"),
                       deals_reader=deals_reader)
        return 200, {"ok": True, **body}
    except tenancy.TenantAccessError as exc:
        return 403, {"ok": False, "error": {"code": "FORBIDDEN", "message": str(exc)}}
    except tenancy.TenantDataError:
        return 503, {"ok": False, "error": {"code": "TENANT_UNAVAILABLE",
                                             "message": "tenant membership is unavailable"}}
    except BrokerAdminError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code,
                                                     "message": exc.message}}
