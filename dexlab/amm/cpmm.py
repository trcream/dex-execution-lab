"""A constant-product pool (x * y = k) in exact integer math.

Every division rounds down, which always favours the pool: a trader can receive less than the exact answer, never more.
The fee stays in the pool, so k grows with every swap. See docs/math.md for the derivation.
"""

from __future__ import annotations

from dataclasses import dataclass

BPS = 10_000

# The fee tiers a pool can be created with, in basis points: 0.01%, 0.05%, 0.30% and 1.00%. Low tiers suit pairs whose
# price rarely moves, high tiers volatile ones. `quote_exact_in` itself accepts any fee in [0, 10000).
FEE_TIERS_BPS = (1, 5, 30, 100)


class PoolError(ValueError):
    """A swap the pool refuses: a zero amount, an empty side, or an output below the trader's minimum."""


@dataclass
class ConstantProductPool:
    """Two reserves and a fee tier in basis points (one of `FEE_TIERS_BPS`). `x_to_y` swaps pay in X and receive Y."""

    reserve_x: int
    reserve_y: int
    fee_bps: int

    def __post_init__(self) -> None:
        if self.reserve_x <= 0 or self.reserve_y <= 0:
            raise PoolError("both reserves must be positive")
        if self.fee_bps not in FEE_TIERS_BPS:
            raise PoolError(f"fee_bps must be one of the fee tiers {FEE_TIERS_BPS}, not {self.fee_bps}")

    @property
    def k(self) -> int:
        return self.reserve_x * self.reserve_y

    def _sides(self, x_to_y: bool) -> tuple[int, int]:
        return (self.reserve_x, self.reserve_y) if x_to_y else (self.reserve_y, self.reserve_x)

    def quote_exact_in(self, amount_in: int, *, x_to_y: bool) -> int:
        """Return the output for paying `amount_in`, without changing the pool."""
        if amount_in <= 0:
            raise PoolError("amount_in must be positive")
        reserve_in, reserve_out = self._sides(x_to_y)
        return quote_exact_in(reserve_in, reserve_out, amount_in, self.fee_bps)

    def swap_exact_in(self, amount_in: int, *, x_to_y: bool, min_out: int = 0) -> int:
        """Pay `amount_in`, move the reserves and return the output; refuse if it falls below `min_out`."""
        amount_out = self.quote_exact_in(amount_in, x_to_y=x_to_y)
        if amount_out < min_out:
            raise PoolError(f"output {amount_out} is below the minimum {min_out}")
        if x_to_y:
            self.reserve_x += amount_in
            self.reserve_y -= amount_out
        else:
            self.reserve_y += amount_in
            self.reserve_x -= amount_out
        return amount_out


def quote_exact_in(reserve_in: int, reserve_out: int, amount_in: int, fee_bps: int) -> int:
    """Return floor(reserve_out * a / (reserve_in + a)), where a = amount_in * (1 - fee), computed with no rounding before the last step."""
    kept = BPS - fee_bps
    numerator = reserve_out * amount_in * kept
    denominator = reserve_in * BPS + amount_in * kept
    return numerator // denominator
