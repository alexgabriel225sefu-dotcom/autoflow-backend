"""Verify the EA's portable commission allocator when a C++ compiler exists.

The allocator uses only syntax shared by MQL5 and C++. This exercises its
actual arithmetic, but MetaEditor is still required to verify EA integration.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile

source = (Path(__file__).resolve().parents[1] / "mt5" / "ApexBridge.mq5").read_text()
start = source.index("double AllocateCloseCommission(")
end = source.index("string BuildDealHistory()", start)
allocator = source[start:end]
assert "AllocateCloseCommission(" in source[end:]
compiler = shutil.which("c++")
if compiler is None:
    print("C++ unavailable; checked that BuildDealHistory calls the allocator")
else:
    harness = """
#include <algorithm>
#include <cassert>
#include <cmath>
double MathMin(double a, double b) { return std::min(a, b); }
""" + allocator + """
void check(double actual, double expected) {
    assert(std::abs(actual - expected) < 1e-8);
}

int main() {
    double closed = 0;
    // Two opening fills followed by a full close.
    double lots = 0.5 + 0.5, fees = -1.25 - 1.25;
    check(AllocateCloseCommission(false, 1, 0, lots, fees, closed), -2.5);
    check(closed, 1);
    check(lots, 0);

    // Partial close, new fill with a different commission, and final close.
    lots = 1; fees = -4;
    check(AllocateCloseCommission(false, .5, 0, lots, fees, closed), -2);
    lots += 1; fees -= 8;
    check(AllocateCloseCommission(false, 1.5, 0, lots, fees, closed), -10);

    // Reversal closes one lot and opens a different half-lot leg.
    lots = 1; fees = -4;
    check(AllocateCloseCommission(true, 1.5, -6, lots, fees, closed), -8);
    check(closed, 1);
    check(lots, .5);
    check(fees, -2);
    check(AllocateCloseCommission(false, .5, -1, lots, fees, closed), -3);
    check(lots, 0);
    check(fees, 0);
}
"""
    with tempfile.TemporaryDirectory() as work:
        unit = Path(work) / "allocation.cpp"
        binary = Path(work) / "allocation"
        unit.write_text(harness)
        subprocess.run([compiler, str(unit), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)
    print("EA allocator passed multi-fill, partial-close/add and INOUT cases")
