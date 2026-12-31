"""For MT5 tests that are not about the broker clock or the account currency.

They sync once with a minimal payload, which is now an outdated EA and opens
nothing. This stands in for a current EA on a USD account whose offset (UTC+0)
is confirmed. The real rules are tested in test_mt5_utc_offset.py and
test_fail_closed_risk_inputs.py.
"""


def confirmed(bridge):
    bridge._clock_state = lambda fields, previous, now: {
        "utc_offset": 0, "utc_offset_pending": None, "clock_issue": None}
    bridge._account_currency = lambda fields: "USD"
