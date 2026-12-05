"""Trading costs for the research simulator: separate, in pips, converted per trade.

PROVENANCE: spread and slippage are ASSUMPTIONS. Commission is partly MEASURED
(see _TABLE notes); everything else below is an assumption.

They are not measured. They are typical retail raw-spread-account magnitudes,
chosen so that "normal" is a plausible good day, "adverse" roughly doubles the
spread and widens slippage, and "stress" is a bad liquidity hour. They are to be
REPLACED, not defended:

  * spread: replace with spread by symbol, hour and session collected read-only
    from a cTrader DEMO account (label such data "demo": demo feeds may not
    reproduce live conditions)
  * commission: EURUSD measured on a Pepperstone DEMO statement (zero-price-move
    deals cost exactly $6.00 per lot round-turn = 0.6 pip); XAUUSD 0.7 pip from
    $7.02 per lot on the same statement. Demo, not live. GBPUSD uses the same
    $6 FX schedule (inferred, not seen as a zero-move deal). USDJPY is still an
    assumption (no zero-move deal in the statement).
  * slippage: it cannot be inferred from spread. It stays a conservative
    assumption until it is calibrated from existing demo executions

Three parts, never mixed:
  spread_pips      the full quoted spread. Half is paid on entry and half on
                   exit (the simulator fills BUY at ask / SELL at bid and exits
                   on the opposite side), so it is charged exactly once.
  commission_pips  the round-turn commission, expressed in pips of the symbol.
  slippage_pips    adverse slip on every market-type fill: the entry, a stop,
                   a time-out exit. A limit target and a gap fill carry none
                   (a gap already IS the slippage).

A cost is expressed in R PER TRADE: price distance of the cost divided by that
trade's own stop distance. One pip is 0.05 R on a 20-pip stop and 0.01 R on a
100-pip stop, so a constant R would misstate every trade.
"""
from dataclasses import dataclass

from apex import forex

SCENARIOS = ("normal", "adverse", "stress")


@dataclass(frozen=True)
class Cost:
    spread_pips: float
    commission_pips: float
    slippage_pips: float


PROVENANCE = ("Spread and slippage are ASSUMPTIONS (spread to be replaced by a cTrader DEMO collection "
              "by symbol/hour/session, labelled demo; slippage is a conservative assumption, not inferable "
              "from spread). Commission (normal/adverse): EURUSD and XAUUSD measured on a Pepperstone DEMO "
              "statement, GBPUSD inferred from the same FX schedule, USDJPY assumed; stress commission assumed.")

# (spread, commission round-turn, slippage per market fill), all in pips of the symbol.
# XAUUSD pip = 0.1 price units (apex.forex.pip_size), so 2.5 pips = $0.25.
_TABLE = {
    "EURUSD": {"normal": (0.6, 0.6, 0.1), "adverse": (1.2, 0.6, 0.3), "stress": (2.5, 1.0, 0.8)},
    "GBPUSD": {"normal": (0.9, 0.6, 0.15), "adverse": (1.8, 0.6, 0.4), "stress": (3.5, 1.0, 1.0)},
    "USDJPY": {"normal": (0.8, 0.7, 0.15), "adverse": (1.6, 0.7, 0.4), "stress": (3.0, 1.0, 1.0)},
    "XAUUSD": {"normal": (2.5, 0.7, 0.5), "adverse": (5.0, 0.7, 1.0), "stress": (10.0, 1.0, 3.0)},
}
TABLE = {sym: {sc: Cost(*v) for sc, v in per.items()} for sym, per in _TABLE.items()}


def get(symbol, scenario):
    try:
        return TABLE[symbol][scenario]
    except KeyError:
        raise KeyError(f"no cost assumption for {symbol!r} / {scenario!r}") from None


def price_of(symbol, pips, ref_price):
    """A distance in pips as a price distance, with the symbol's own pip size."""
    return float(pips) * forex.pip_size(symbol, ref_price)


def cost_in_r(cost_price, stop_distance):
    """A cost as a share of this trade's own risk."""
    if stop_distance <= 0:
        raise ValueError("stop distance must be positive")
    return float(cost_price) / float(stop_distance)
