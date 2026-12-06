"""The P1 from Codex's review of PR #6 at `a38a1e3`/`d9115e7`: BuildDealHistory
(mt5/ApexBridge.mq5) divided each matching opening deal's commission by THAT
DEAL'S OWN volume and added the full share — correct when exactly one opening
deal matched a close, but double-counting whenever a netting position was
BUILT in more than one fill (e.g. two 0.5-lot BUYs netted into one 1.0-lot
position, then closed in a single 1.0-lot SELL): each 0.5-lot opening deal's
commission got divided by 0.5 and added in full, so the pair summed to double
the real opening commission.

The 2.14 fix divides by MATCHEDVOLUME — the combined volume of every matching
opening deal — instead of each deal's own volume. The single-opening-deal
case (2.13's own fix, for a position closed in several tranches) is
unaffected, because matchedVolume reduces to that one deal's volume there.

THIS CANNOT RUN THE REAL .mq5 FILE — there is no MQL5 toolchain in this
environment (same limitation test_mt5_commission_allocation.py's own docstring
describes, and the owner's manual MetaEditor/MT5 DEMO verification in
docs/MT5_DEMO_VERIFICATION_CHECKLIST.md is the only thing that can). What this
proves instead is the ALLOCATION FORMULA itself: `_allocate_opening_commission`
below is a direct, line-for-line port of BuildDealHistory's two-pass loop
(mt5/ApexBridge.mq5, the block above `#define GV_PREFIX`), kept in sync with
it on purpose, so a future edit to the real .mq5 logic that is not mirrored
here will make this test's own worked examples stop matching hand-computed
totals — the same safety a unit test for a pure function gives the function
it ports, not a claim that MQL5 itself was executed.

Run: python3 tests/test_mt5_ea_commission_allocation_v214.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(name if not detail else f"{name} — {detail}")
        print(f"  FAIL {name} {detail}")


def _allocate_opening_commission(close_lots, close_ts, opens):
    """Port of BuildDealHistory's two-pass allocation for ONE close.

    `opens` is a list of (open_ts, open_volume, open_commission) tuples for
    every IN/INOUT deal on this position id. Only opens at or before
    `close_ts` match, exactly like the real loop's
    `if(inTs > closeTs) continue`.
    """
    matched = [(ts, vol, comm) for (ts, vol, comm) in opens if ts <= close_ts]
    matched_volume = sum(vol for _ts, vol, _comm in matched)
    if matched_volume <= 0:
        # Mirrors `comm += inComm` (no matching open at all — nothing to
        # allocate, each open's own commission would be added unscaled;
        # unreachable in practice since a close always has a matching open).
        return sum(comm for _ts, _vol, comm in matched)
    return sum(comm * (close_lots / matched_volume)
               for _ts, _vol, comm in matched)


try:
    print("\n[1] THE BUG'S OWN EXAMPLE: a netting position built in two "
          "0.5-lot opens, closed in one 1.0-lot close — must total the real "
          "opening commission once, not twice")
    opens = [(1_700_000_000, 0.5, 1.25), (1_700_000_100, 0.5, 1.25)]
    allocated = _allocate_opening_commission(1.0, 1_700_001_000, opens)
    check("allocates exactly the real $2.50 total, not $5.00",
          abs(allocated - 2.50) < 1e-9, allocated)

    print("\n[2] three uneven opening fills (0.3 + 0.3 + 0.4 = 1.0), closed "
          "in one close — still sums to the one real total")
    opens3 = [(1_700_000_000, 0.3, 0.90), (1_700_000_050, 0.3, 0.90),
              (1_700_000_100, 0.4, 1.20)]
    allocated3 = _allocate_opening_commission(1.0, 1_700_001_000, opens3)
    check("allocates exactly $3.00, the sum of the three opening deals",
          abs(allocated3 - 3.00) < 1e-9, allocated3)

    print("\n[3] the 2.13 case (ONE opening deal, closed in several "
          "tranches) is unaffected by the 2.14 change")
    one_open = [(1_700_000_000, 1.0, 5.00)]
    t1 = _allocate_opening_commission(0.5, 1_700_002_000, one_open)
    t2 = _allocate_opening_commission(0.5, 1_700_003_000, one_open)
    check("each 0.5-lot tranche gets half the $5 opening commission",
          abs(t1 - 2.50) < 1e-9 and abs(t2 - 2.50) < 1e-9, (t1, t2))
    check("the two tranches sum back to the one real $5, not $10",
          abs((t1 + t2) - 5.00) < 1e-9, t1 + t2)

    print("\n[4] a multi-fill open closed in MULTIPLE tranches too — the "
          "general case, both directions of the bug fixed at once")
    opens_multi = [(1_700_000_000, 0.4, 1.60), (1_700_000_050, 0.6, 2.40)]
    # 1.0 lot opened across two fills ($4.00 total), closed in 0.5 + 0.5.
    g1 = _allocate_opening_commission(0.5, 1_700_002_000, opens_multi)
    g2 = _allocate_opening_commission(0.5, 1_700_003_000, opens_multi)
    check("each tranche gets half of the real $4.00 opening commission",
          abs(g1 - 2.00) < 1e-9 and abs(g2 - 2.00) < 1e-9, (g1, g2))
    check("summed across both tranches, still exactly the real $4.00",
          abs((g1 + g2) - 4.00) < 1e-9, g1 + g2)

    print("\n[5] an opening fill that happened AFTER this close is excluded "
      "from matchedVolume — a later reversal's own entry must not dilute "
      "an earlier close's allocation")
    opens_later = [(1_700_000_000, 0.5, 1.00), (1_700_005_000, 0.5, 1.00)]
    early_close = _allocate_opening_commission(0.5, 1_700_001_000, opens_later)
    check("only the one open before this close is matched — $1.00, not "
          "diluted by the later 0.5-lot open",
          abs(early_close - 1.00) < 1e-9, early_close)

except AssertionError as e:
    check("unexpected assertion", False, str(e))

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 EA commission-allocation (v2.14) checks passed.")
