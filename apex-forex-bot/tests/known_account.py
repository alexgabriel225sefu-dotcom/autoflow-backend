"""For order-gate tests that are not about the client's loss limits.

An order needs a readable balance and open result. This is a flat account, as
the running loop publishes it. The limits are tested in test_risk_shield.py.
"""
FLAT = {"balance": 10000.0, "startBalance": 10000.0,
        "floatingPnl": 0.0, "equitySource": "broker"}
