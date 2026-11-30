"""Risk metrics next to expectancy: max drawdown, longest losing streak, profit factor.

Trades are taken in EXIT order and sized at a fixed fraction of current equity per
trade, compounded: equity *= 1 + risk_frac * R. This is a one-account sketch of a
pooled set of trades. It does not model overlapping positions on different symbols
or margin; it is meant to show how a streak of R-multiples would feel, not to
forecast an account.
"""


def equity_stats(rs, risk_frac):
    """rs: R multiples in exit order. Returns {n, final_equity_pct, max_dd_pct,
    longest_losing_streak, profit_factor, win_rate_pct}. profit_factor is None when
    there is no loss (it would be infinite) and 0.0 when there is no win."""
    eq = peak = 1.0
    dd = 0.0
    streak = longest = 0
    wins = losses = 0.0
    n_win = 0
    for r in rs:
        r = float(r)
        eq *= 1.0 + risk_frac * r
        peak = max(peak, eq)
        if peak > 0:
            dd = max(dd, (peak - eq) / peak)
        if r < 0:
            streak += 1
            longest = max(longest, streak)
            losses += -r
        else:
            streak = 0
            if r > 0:
                wins += r
                n_win += 1
    n = len(rs)
    if losses > 0:
        pf = wins / losses
    else:
        pf = None if wins > 0 else 0.0
    return {"n": n, "final_equity_pct": 100.0 * (eq - 1.0), "max_dd_pct": 100.0 * dd,
            "longest_losing_streak": longest, "profit_factor": pf,
            "win_rate_pct": (100.0 * n_win / n) if n else 0.0}
