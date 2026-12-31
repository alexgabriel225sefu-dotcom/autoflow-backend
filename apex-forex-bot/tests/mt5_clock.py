"""For MT5 tests that are not about the broker clock, the account currency,
open positions or the loss limits.

They sync once with a minimal payload, which is now an outdated EA and opens
nothing. This stands in for a current EA on a USD account whose offset (UTC+0)
is confirmed. The real rules are tested in test_mt5_utc_offset.py and
test_fail_closed_risk_inputs.py and test_risk_shield.py.
"""


def confirmed(bridge):
    bridge._clock_state = lambda fields, previous, now: {
        "utc_offset": 0, "utc_offset_pending": None, "clock_issue": None}
    bridge._account_currency = lambda fields: "USD"
    bridge._position_issue = lambda st: None
    bridge._symbol_held = lambda st, market: False
    bridge._risk_stop = lambda user_id, st: None
