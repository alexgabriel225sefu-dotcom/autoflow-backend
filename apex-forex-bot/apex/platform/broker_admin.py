"""Tenant-scoped broker-admin aggregates.

This first server slice deliberately has no client list and no trading control.
It returns totals only.  Volume comes from broker closing-deal history, never
from the client trade journal: the journal has no size field.  A deal must
carry an explicit per-symbol ``contractSize`` (or a broker-provided symbol map)
before lots can be calculated.  A missing contract size, price, or USD FX rate
makes that broker/month unavailable rather than a guessed zero.
"""

import hashlib
import json
import math
import re
from datetime import datetime, timezone

from apex.platform import admin_audit, tenancy

MODES = ("demo", "live")
UNAVAILABLE = "unavailable"
NOT_APPLICABLE = "not_applicable"
_CURRENCIES = frozenset(("AUD", "CAD", "CHF", "EUR", "GBP", "JPY", "NZD",
                         "USD", "XAG", "XAU"))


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
        # The broker symbol is the key. Do not normalize away a suffix before
        # looking it up: EURUSD.m and EURUSD can have different contracts.
        raw = symbols.get(str(deal.get("symbol") or ""))
        if isinstance(raw, dict):
            raw = raw.get("contractSize", raw.get("contract_size"))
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
    raw_symbol = str(deal.get("symbol") or "")
    symbol = re.sub(r"[^A-Za-z]", "", raw_symbol).upper()
    price = _finite(deal.get("entry", deal.get("entryPrice")))
    if not symbol or price is None or price <= 0:
        return None
    pair = None
    for offset in range(max(0, len(symbol) - 5)):
        candidate = symbol[offset:offset + 6]
        if (len(candidate) == 6 and candidate[:3] in _CURRENCIES
                and candidate[3:] in _CURRENCIES):
            pair = candidate
            break
    if pair and pair.startswith("USD"):
        return units
    if pair and pair.endswith("USD"):
        return units * price
    rate = _finite(deal.get("quoteUsdRate", deal.get("usdRate")))
    if rate is None or rate <= 0:
        return None
    return units * price * rate


def calculate_deals(rows):
    """Calculate one account's already-collected closes without broker I/O.

    ``contractSizes`` is keyed by the exact broker symbol.  A USD conversion
    rate must have been saved with the close; this function never fetches old
    quotes. Missing close time or contract size makes the result unavailable.
    Missing conversion rate keeps the lot total, counts the trade as
    unconverted, and marks the result partial.
    """
    if rows is None:
        return UNAVAILABLE
    volume_usd = 0.0
    lots = 0.0
    unconverted = 0
    for deal in rows:
        if not isinstance(deal, dict):
            return UNAVAILABLE
        if _finite(deal.get("closedAt")) is None:
            return UNAVAILABLE
        size = _deal_size(deal, deal.get("contractSizes"))
        if size is None:
            return UNAVAILABLE
        units, deal_lots = size
        notional = _notional_usd(deal, units)
        if notional is None:
            unconverted += 1
        else:
            volume_usd += notional
        lots += deal_lots
    return {"status": "partial" if unconverted else "ok",
            "partial": bool(unconverted), "volumeUsd": round(volume_usd, 2),
            "lots": round(lots, 8), "unconvertedTrades": unconverted}


def mode_total(requested_mode, *, account_mode, read_status, rows):
    """Distinguish no account, an empty account, and a failed read."""
    if read_status in ("env_mismatch", "not_connected") \
            or account_mode != requested_mode:
        return NOT_APPLICABLE
    if read_status != "ok":
        return UNAVAILABLE
    return calculate_deals(rows or [])


def combine_totals(results):
    """Combine stored per-client results without hiding missing clients."""
    included = [row for row in results if isinstance(row, dict)]
    missing = sum(1 for row in results if row == UNAVAILABLE
                  or (isinstance(row, dict) and row.get("status") == UNAVAILABLE))
    if not included:
        return NOT_APPLICABLE if not missing else {
            "status": "partial", "partial": True, "clientsIncluded": 0,
            "clientsMissing": missing, "volumeUsd": 0.0, "lots": 0.0}
    volume = sum(float(row.get("volumeUsd") or 0) for row in included)
    lots = sum(float(row.get("lots") or 0) for row in included)
    partial = bool(missing or any(row.get("partial")
                                  or row.get("status") == "partial"
                                  for row in included))
    return {"status": "partial" if partial else "ok", "partial": partial,
            "clientsIncluded": len(included), "clientsMissing": missing,
            "volumeUsd": round(volume, 2), "lots": round(lots, 8),
            "unconvertedTrades": sum(int(row.get("unconvertedTrades") or 0)
                                     for row in included)}


def _deal_id(row):
    value = row.get("dealId", row.get("deal_id"))
    if value not in (None, ""):
        return str(value)
    # Older connector rows lack a deal id. Keep distinct partial legs when
    # their broker-visible facts differ, while remaining stable across restarts.
    body = {key: row.get(key) for key in
            ("positionId", "closedAt", "units", "lots", "netPnl", "exitPrice")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def collect_closes(rows, *, seen_ids=()):
    """Read-only, idempotent collection filter; persistence belongs to PR 2."""
    seen = {str(value) for value in seen_ids}
    out = []
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        key = _deal_id(row)
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(row))
    return out


def metrics(user_id, *, month=None, now=None, deals_reader=None):
    """Return tenant totals only; stored totals are introduced by PR 2.

    ``deals_reader`` is accepted only for source compatibility with tests and
    callers from the draft. It is intentionally never called here.
    """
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
    member_ids = tenancy.member_ids(membership["tenantId"])
    active = len(member_ids)
    del start, end, deals_reader
    return {"month": month, "activeClients": active,
            "demo": UNAVAILABLE, "live": UNAVAILABLE}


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
