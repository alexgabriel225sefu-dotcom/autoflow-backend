"""Did the run actually evaluate what it claims to have evaluated?

A strategy that raises on a bar is not "a strategy with no signal on that bar":
the result would be computed on fewer decisions than the report says. Every
exception is counted (research.signals.generate) and this module turns the
counts into one of three statuses, shown as a banner at the top of the report
and as the process exit code:

  COMPLETE    exit 0   no exception anywhere
  INCOMPLETE  exit 2   some exceptions, each below the failure rate
  FAILED      exit 3   a strategy or the indicators raised on more than
                       FAIL_RATE of the bars, a worker is missing, or no result
"""
COMPLETE, INCOMPLETE, FAILED = "COMPLETE", "INCOMPLETE", "FAILED"
EXIT_CODE = {COMPLETE: 0, INCOMPLETE: 2, FAILED: 3}
FAIL_RATE = 0.05


def assess(tasks, expected):
    """tasks: [{"tf", "sym", "errors": {...}, "unpaired": int}]; expected: [(tf, sym)].
    Returns (status, [reason, ...])."""
    reasons, status = [], COMPLETE
    got = {(t["tf"], t["sym"]) for t in tasks}
    for k in expected:
        if k not in got:
            reasons.append(f"{k[0]} {k[1]}: no result")
            status = FAILED
    for t in tasks:
        e = t.get("errors") or {}
        bars = max(1, int(e.get("bars") or 0))
        where = f"{t['tf']} {t['sym']}"
        ind = int(e.get("indicator_errors") or 0)
        if ind:
            rate = ind / bars
            reasons.append(f"{where}: indicators raised on {ind} of {bars} bars ({100 * rate:.2f}%); "
                           f"{(e.get('first_error') or {}).get('indicators', '')}")
            status = FAILED if rate > FAIL_RATE else (status if status == FAILED else INCOMPLETE)
        for m, n in sorted((e.get("strategy_errors") or {}).items()):
            rate = n / bars
            reasons.append(f"{where} {m}: raised on {n} of {bars} bars ({100 * rate:.2f}%); "
                           f"{(e.get('first_error') or {}).get(m, '')}")
            status = FAILED if rate > FAIL_RATE else (status if status == FAILED else INCOMPLETE)
        if t.get("unpaired"):
            reasons.append(f"{where}: {t['unpaired']} strategy signals had no baseline cell to pair with")
            status = status if status == FAILED else INCOMPLETE
    return status, reasons
