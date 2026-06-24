"""Fixed-point math (§5.4.2): natural log used by the RPIP-30 node-weight curve.

All values are 1e18-scaled. `ln(x)` treats `x` as a 1e18-scaled real number and
returns a 1e18-scaled result. Per the spec:

    ln(x) = (1E · log2(x)) / log2(e),   log2(e) = 1_442695040888963407

`log2` is computed by taking the most-significant bit for the integer part and
60 iterations of binary fractional refinement (PRBMath/ABDK-style).

Integer-only; division truncates (operands non-negative).
"""

from __future__ import annotations

ONE = 10**18
LOG2_E = 1_442695040888963407  # log2(e), 1e18-scaled
_ITERS = 60


def log2(x: int) -> int:
    """Binary logarithm of a 1e18-scaled real number x >= 1.0 (i.e. x >= ONE)."""
    if x < ONE:
        raise ValueError(f"log2 domain: x must be >= 1e18, got {x}")

    # Integer part: n = floor(log2(x / ONE)).
    n = (x // ONE).bit_length() - 1
    result = n * ONE

    # y = x / 2^n  ->  y in [ONE, 2*ONE)
    y = x >> n
    if y == ONE:
        return result

    # Fractional part: 60 rounds of squaring.
    delta = ONE
    for _ in range(_ITERS):
        delta >>= 1
        y = (y * y) // ONE
        if y >= 2 * ONE:
            result += delta
            y >>= 1
    return result


def ln(x: int) -> int:
    """Natural log of a 1e18-scaled real number x >= 1.0."""
    return (ONE * log2(x)) // LOG2_E
