"""Which of the client's accounts are demo and which are live, and why.

The type is never decided here. cTrader reports a `live` flag per account and
`ctrader_link` records it as `mode`; this module only READS that record and says
it in words, with the one thing a client wants next to a live account: what
stands between it and a live order.

THREE KINDS, NEVER TWO

  demo        cTrader reported a demo account
  live        cTrader reported a live account
  unverified  anything else. Unknown is not folded into demo: a live account
              that looks like a demo one is the mistake this exists to prevent.

An unverified account is shown with the same "no live order" outcome as a live
one that is not enabled. Reading this never changes anything and never places
an order.
"""
from apex.platform import live_pilot as _pilot

DEMO, LIVE, UNVERIFIED = "demo", "live", "unverified"

_BASIS = {
    DEMO: "cTrader reported this as a demo account.",
    LIVE: "cTrader reported this as a live account.",
    UNVERIFIED: "cTrader did not say whether this is a live or a demo account.",
}


def kind_of(mode):
    m = str(mode or "").strip().lower()
    return m if m in (DEMO, LIVE) else UNVERIFIED


def _live_state(user_id, ctid, live_allowed):
    """(state, text) for an account that is, or may be, live."""
    if not live_allowed:
        return ("not_enabled", "Live accounts are not enabled on this deployment, "
                               "so no order is sent to this account.")
    refusal = _pilot.check_identity(user_id, ctid)
    if refusal is None:
        return ("in_pilot", "This account is in the live pilot. A live order "
                            "still needs the licence, your approval and the "
                            "release switch, and is limited in size.")
    code = refusal[0]
    if code == _pilot.PILOT_UNCONFIGURED:
        return ("pilot_unconfigured", "The live pilot is not set up, so no live "
                                      "order is sent to this account.")
    return ("not_in_pilot", "This account is not part of the live pilot, which "
                            "is limited to the operator's own account.")


def classify(user_id, status, mt5_status=None):
    """Per-account kinds from a `ctrader_link.public_status` dict, plus one
    extra row for this user's MT5 bridge when `mt5_status` says it is linked.

    `mt5_status` is `apex.platform.mt5_link.public_status(user_id)`, or None
    — the caller passes it only where it already has it, so every existing
    caller that does not (yet) know about MT5 keeps getting exactly the
    output it always did: this parameter is additive, never required, and a
    cTrader-only call produces a byte-identical result to before MT5 existed.

    cTrader's `status.get("connected")` being False no longer short-circuits
    the whole answer: a client with no cTrader link but a connected MT5
    bridge must still see that account, not an empty list that reads as
    "nothing connected" when something is.
    """
    ctrader_connected = isinstance(status, dict) and bool(status.get("connected"))
    selected = (status.get("selected") or {}).get("ctid") if ctrader_connected else None
    live_allowed = bool(status.get("liveAllowed")) if ctrader_connected else False
    rows, counts = [], {DEMO: 0, LIVE: 0, UNVERIFIED: 0}
    if ctrader_connected:
        for a in status.get("accounts") or []:
            if not isinstance(a, dict):
                continue
            kind = kind_of(a.get("mode"))
            counts[kind] += 1
            row = {"ctid": a.get("ctid"), "broker": "ctrader",
                   "label": a.get("label"), "kind": kind, "basis": _BASIS[kind],
                   "selected": selected is not None and str(selected) == str(a.get("ctid"))}
            if kind == DEMO:
                row["liveState"] = None
                row["liveText"] = "Demo account: automation can run here with no real money."
            elif kind == LIVE:
                row["liveState"], row["liveText"] = _live_state(user_id, a.get("ctid"), live_allowed)
            else:
                row["liveState"] = "unverified"
                row["liveText"] = ("Treated as live and closed: no order is sent "
                                   "until cTrader reports the account type.")
            rows.append(row)
    if isinstance(mt5_status, dict) and mt5_status.get("linked"):
        # The EA reports market data and a position, never an account-type
        # flag (see mt5/ApexBridge.mq5 — it was not asked to, and changing
        # its wire format is its own decision, not a side effect of this
        # one). So an MT5 account can never be classified DEMO or LIVE from
        # anything it says; UNVERIFIED is not a gap here, it is the honest
        # ceiling, and it carries the same closed-to-live treatment any
        # unverified account gets.
        counts[UNVERIFIED] += 1
        live_state, live_text = _live_state(user_id, None, live_allowed)
        rows.append({
            "ctid": None, "broker": "mt5", "label": "MT5 bridge",
            "kind": UNVERIFIED,
            "basis": "the MT5 bridge does not report whether this is a demo "
                     "or a live account.",
            "selected": False,
            "liveState": live_state, "liveText": live_text,
            "connected": bool(mt5_status.get("connected")),
        })
    return {"status": "ok", "connected": ctrader_connected or bool(rows),
            "accounts": rows,
            "summary": {"demo": counts[DEMO], "live": counts[LIVE],
                        "unverified": counts[UNVERIFIED]}}
