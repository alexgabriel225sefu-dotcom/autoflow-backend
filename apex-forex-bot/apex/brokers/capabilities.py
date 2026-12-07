"""Which optional broker-adapter methods a given broker instance actually
implements, by introspection rather than a hand-maintained per-broker list.

WHY THIS EXISTS

Every gap between CtraderBroker and MT5Broker found so far (amend_sltp,
get_closed_deal_pnl, min_units, get_quote, get_positions_pnl,
close_position_by_id) was discovered the same ad hoc way: a call site wraps
the call in `hasattr(broker, "...")` or `try/except` and silently takes the
degraded branch. That protects the trading loop, but it means nothing
upstream — the UI included — can ever tell "this feature is unavailable on
your broker" before the user notices a feature that just quietly never
does anything (amend_sltp on MT5 was exactly this: silently skipped, no
log, no warning, for as long as MT5Broker had no such method at all).

This module does not replace any of those existing guards — they stay,
because a capability can still fail at call time even when it's present.
It gives callers (chiefly the API layer, for the web UI) an explicit,
introspection-based answer to "can this broker do X" they can ask BEFORE
calling, so the answer can never drift from what the adapter actually
implements: there is nothing to keep in sync by hand.
"""

# The optional broker methods known to differ between adapters today. Kept
# as a tuple of names, not imported callables, so this module never has to
# import apex.brokers.ctrader/mt5_bridge (and their own heavy imports) just
# to describe which methods matter.
OPTIONAL_METHODS = (
    "amend_sltp",
    "get_closed_deal_pnl",
    "min_units",
    "get_quote",
    "get_positions_pnl",
    "close_position_by_id",
)


def capabilities_of(broker) -> frozenset:
    """The subset of OPTIONAL_METHODS this broker instance actually has,
    as a frozenset of names. A method that exists but always fails/returns
    None at runtime (e.g. an unreachable broker) still counts as present
    here — this answers "does the adapter implement it", not "will the
    next call succeed", which is exactly the distinction the existing
    call-site try/except guards already handle."""
    return frozenset(
        name for name in OPTIONAL_METHODS if callable(getattr(broker, name, None)))


def missing_capabilities(broker) -> frozenset:
    """The complement of capabilities_of — what this broker is known NOT
    to support, for a caller that wants to render "unavailable on your
    broker" rather than enumerate what IS available."""
    return frozenset(OPTIONAL_METHODS) - capabilities_of(broker)
