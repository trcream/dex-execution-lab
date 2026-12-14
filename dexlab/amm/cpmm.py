"""A constant-product pool (x * y = k) in exact integer math.

Rounding contract: every amount is computed from exact integers with one division at the end, rounded in the pool's
favour.

- Exact input (`quote_exact_in`, `swap_exact_in`): the output is rounded DOWN. The trader receives at most the exact
  answer and less than one unit below it.
- Exact output (`quote_exact_out`, `swap_exact_out`): the input is rounded UP. The trader pays at least the exact answer
  and less than one unit above it. It is the smallest input whose exact-input quote reaches the output.

So a trader never gets more than the curve gives, or pays less than it asks. The fee stays in the pool, so k never
falls. See docs/math.md for the derivation.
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

    def quote_exact_out(self, amount_out: int, *, x_to_y: bool) -> int:
        """Return the input needed to receive exactly `amount_out`, without changing the pool."""
        reserve_in, reserve_out = self._sides(x_to_y)
        if not 0 < amount_out < reserve_out:
            raise PoolError(f"amount_out must be in (0, {reserve_out})")
        return quote_exact_out(reserve_in, reserve_out, amount_out, self.fee_bps)

    def swap_exact_out(self, amount_out: int, *, x_to_y: bool, max_in: int | None = None) -> int:
        """Receive exactly `amount_out`, move the reserves and return the input paid; refuse if it is above `max_in`."""
        amount_in = self.quote_exact_out(amount_out, x_to_y=x_to_y)
        if max_in is not None and amount_in > max_in:
            raise PoolError(f"input {amount_in} is above the maximum {max_in}")
        self._move(amount_in, amount_out, x_to_y)
        return amount_in

    def remove_liquidity(self, share_bps: int) -> tuple[int, int]:
        """Withdraw `share_bps` of each reserve, rounded down so the pool keeps any remainder, and return (x, y) removed.

        Both sides shrink by the same share, so the price barely moves, but the pool gets shallower and k falls.
        """
        if not 0 < share_bps < BPS:
            raise PoolError("share_bps must be in (0, 10000)")
        dx = self.reserve_x * share_bps // BPS
        dy = self.reserve_y * share_bps // BPS
        self.reserve_x -= dx
        self.reserve_y -= dy
        return dx, dy

    def _move(self, amount_in: int, amount_out: int, x_to_y: bool) -> None:
        if x_to_y:
            self.reserve_x += amount_in
            self.reserve_y -= amount_out
        else:
            self.reserve_y += amount_in
            self.reserve_x -= amount_out

    def swap_exact_in(self, amount_in: int, *, x_to_y: bool, min_out: int = 0) -> int:
        """Pay `amount_in`, move the reserves and return the output; refuse if it falls below `min_out`."""
        amount_out = self.quote_exact_in(amount_in, x_to_y=x_to_y)
        if amount_out < min_out:
            raise PoolError(f"output {amount_out} is below the minimum {min_out}")
        self._move(amount_in, amount_out, x_to_y)
        return amount_out


def quote_exact_in(reserve_in: int, reserve_out: int, amount_in: int, fee_bps: int) -> int:
    """Return floor(reserve_out * a / (reserve_in + a)), where a = amount_in * (1 - fee), rounded only at the end (down)."""
    kept = BPS - fee_bps
    numerator = reserve_out * amount_in * kept
    denominator = reserve_in * BPS + amount_in * kept
    return numerator // denominator


def quote_exact_out(reserve_in: int, reserve_out: int, amount_out: int, fee_bps: int) -> int:
    """Return ceil(reserve_in * o / ((reserve_out - o) * (1 - fee))) for o = amount_out, rounded only at the end (up).

    Needs 0 < amount_out < reserve_out: the curve never gives up a whole reserve.
    """
    kept = BPS - fee_bps
    numerator = reserve_in * amount_out * BPS
    denominator = (reserve_out - amount_out) * kept
    return -(-numerator // denominator)
