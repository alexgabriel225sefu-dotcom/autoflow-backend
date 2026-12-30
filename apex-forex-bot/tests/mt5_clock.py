"""For MT5 tests that are not about the broker clock.

They sync once with a minimal payload, which is now an outdated EA and opens
nothing. This stands in for a current EA whose offset (UTC+0) is confirmed.
The real offset rules are tested in test_mt5_utc_offset.py.
"""


def confirmed(bridge):
    bridge._clock_state = lambda fields, previous, now: {
        "utc_offset": 0, "utc_offset_pending": None, "clock_issue": None}
