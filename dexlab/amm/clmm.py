"""A concentrated-liquidity pool: positions on tick ranges, swaps that cross ticks, and fee growth per position.

All in exact integers; see dexlab/amm/clmath.py for the price formulas and docs/math.md for the derivation.

Fees are tracked as "fee growth": the fee earned per unit of liquidity, in Q128, summed over the swap steps where that
liquidity was active. Each tick remembers the growth on its far side ("outside"), flipped every time the price crosses
it, so the growth inside any range can be read from the global value and its two ticks without walking every step.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from dataclasses import dataclass, field

from dexlab.amm.clmath import (
    MAX_SQRT_PRICE,
    MAX_TICK,
    MIN_SQRT_PRICE,
    MIN_TICK,
    Q128,
    TICK_SPACING,
    amount_x_delta,
    amount_y_delta,
    sqrt_price_at_tick,
    swap_step,
    tick_at_sqrt_price,
)
from dexlab.amm.cpmm import FEE_TIERS_BPS, PoolError


class InsufficientLiquidity(PoolError):
    """The swap would push the price past the end of the tick range before its input is spent."""


@dataclass
class Tick:
    liquidity_gross: int = 0  # total liquidity of positions that start or end here
    liquidity_net: int = 0  # liquidity added when the price crosses this tick upward
    fee_growth_outside_x: int = 0
    fee_growth_outside_y: int = 0


@dataclass
class Position:
    liquidity: int = 0
    fee_growth_inside_x_last: int = 0
    fee_growth_inside_y_last: int = 0
    owed_x: int = 0  # withdrawn principal plus earned fees, waiting to be collected
    owed_y: int = 0


@dataclass(frozen=True)
class Step:
    """One swap step, kept for inspection: where it ran, with what liquidity, and what it moved."""

    sqrt_start: int
    sqrt_end: int
    liquidity: int
    amount_in: int
    amount_out: int
    fee: int


@dataclass
class ConcentratedPool:
    """Starts empty at `sqrt_price` (Q96). Liquidity comes from `mint`. `x_to_y` swaps pay X and receive Y."""

    fee_bps: int
    sqrt_price: int
    tick: int = field(init=False)
    liquidity: int = 0
    fee_growth_global_x: int = 0
    fee_growth_global_y: int = 0
    balance_x: int = 0
    balance_y: int = 0
    ticks: dict[int, Tick] = field(default_factory=dict)
    initialized: list[int] = field(default_factory=list)  # sorted ticks with liquidity_gross > 0
    positions: dict[tuple[str, int, int], Position] = field(default_factory=dict)
    last_steps: list[Step] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.fee_bps not in FEE_TIERS_BPS:
            raise PoolError(f"fee_bps must be one of the fee tiers {FEE_TIERS_BPS}, not {self.fee_bps}")
        if not MIN_SQRT_PRICE <= self.sqrt_price < MAX_SQRT_PRICE:
            raise PoolError("starting price outside the tick range")
        self.tick = tick_at_sqrt_price(self.sqrt_price)

    @property
    def tick_spacing(self) -> int:
        return TICK_SPACING[self.fee_bps]

    # The simulator sizes trades from these, like a constant-product pool's reserves.
    @property
    def reserve_x(self) -> int:
        return self.balance_x

    @property
    def reserve_y(self) -> int:
        return self.balance_y

    # ---- positions ----

    def _check_range(self, lower: int, upper: int) -> None:
        if not MIN_TICK <= lower < upper <= MAX_TICK:
            raise PoolError(f"range [{lower}, {upper}) is empty or outside [{MIN_TICK}, {MAX_TICK}]")
        if lower % self.tick_spacing or upper % self.tick_spacing:
            raise PoolError(f"range bounds must be multiples of the tick spacing {self.tick_spacing}")

    def _amounts(self, lower: int, upper: int, liquidity: int, round_up: bool) -> tuple[int, int]:
        """The X and Y that `liquidity` on [lower, upper) holds at the current price."""
        sa, sb = sqrt_price_at_tick(lower), sqrt_price_at_tick(upper)
        if self.tick < lower:
            return amount_x_delta(sa, sb, liquidity, round_up), 0
        if self.tick >= upper:
            return 0, amount_y_delta(sa, sb, liquidity, round_up)
        return (
            amount_x_delta(self.sqrt_price, sb, liquidity, round_up),
            amount_y_delta(sa, self.sqrt_price, liquidity, round_up),
        )

    def fee_growth_inside(self, lower: int, upper: int) -> tuple[int, int]:
        """Fee growth per unit of liquidity earned inside [lower, upper), from the global value and the two ticks."""
        lo, hi = self.ticks[lower], self.ticks[upper]
        result = []
        for glob, lo_out, hi_out in (
            (self.fee_growth_global_x, lo.fee_growth_outside_x, hi.fee_growth_outside_x),
            (self.fee_growth_global_y, lo.fee_growth_outside_y, hi.fee_growth_outside_y),
        ):
            below = lo_out if self.tick >= lower else glob - lo_out
            above = hi_out if self.tick < upper else glob - hi_out
            result.append(glob - below - above)
        return result[0], result[1]

    def _update_tick(self, tick: int, delta: int, is_upper: bool) -> None:
        info = self.ticks.get(tick)
        if info is None:
            info = Tick()
            # By convention, all growth so far happened below the current tick.
            if tick <= self.tick:
                info.fee_growth_outside_x = self.fee_growth_global_x
                info.fee_growth_outside_y = self.fee_growth_global_y
            self.ticks[tick] = info
            insort(self.initialized, tick)
        info.liquidity_gross += delta
        info.liquidity_net += -delta if is_upper else delta

    def _clear_tick_if_unused(self, tick: int) -> None:
        if self.ticks[tick].liquidity_gross == 0:
            del self.ticks[tick]
            self.initialized.pop(bisect_left(self.initialized, tick))

    def _settle_fees(self, pos: Position, lower: int, upper: int) -> None:
        """Credit the position with fees earned since its last update (rounded down)."""
        inside_x, inside_y = self.fee_growth_inside(lower, upper)
        pos.owed_x += pos.liquidity * (inside_x - pos.fee_growth_inside_x_last) // Q128
        pos.owed_y += pos.liquidity * (inside_y - pos.fee_growth_inside_y_last) // Q128
        pos.fee_growth_inside_x_last, pos.fee_growth_inside_y_last = inside_x, inside_y

    def mint(self, owner: str, lower: int, upper: int, liquidity: int) -> tuple[int, int]:
        """Add `liquidity` on [lower, upper) for `owner` and return the (X, Y) deposited, rounded up."""
        self._check_range(lower, upper)
        if liquidity <= 0:
            raise PoolError("liquidity must be positive")
        self._update_tick(lower, liquidity, is_upper=False)
        self._update_tick(upper, liquidity, is_upper=True)
        pos = self.positions.setdefault((owner, lower, upper), Position())
        self._settle_fees(pos, lower, upper)
        pos.liquidity += liquidity
        if lower <= self.tick < upper:
            self.liquidity += liquidity
        amount_x, amount_y = self._amounts(lower, upper, liquidity, round_up=True)
        self.balance_x += amount_x
        self.balance_y += amount_y
        return amount_x, amount_y

    def burn(self, owner: str, lower: int, upper: int, liquidity: int) -> tuple[int, int]:
        """Remove `liquidity` from a position; its (X, Y), rounded down, become owed. Returns that principal."""
        pos = self.positions.get((owner, lower, upper))
        if pos is None or not 0 < liquidity <= pos.liquidity:
            raise PoolError("no such liquidity to burn")
        self._settle_fees(pos, lower, upper)
        pos.liquidity -= liquidity
        if lower <= self.tick < upper:
            self.liquidity -= liquidity
        amount_x, amount_y = self._amounts(lower, upper, liquidity, round_up=False)
        pos.owed_x += amount_x
        pos.owed_y += amount_y
        self._update_tick(lower, -liquidity, is_upper=False)
        self._update_tick(upper, -liquidity, is_upper=True)
        self._clear_tick_if_unused(lower)
        self._clear_tick_if_unused(upper)
        return amount_x, amount_y

    def collect(self, owner: str, lower: int, upper: int) -> tuple[int, int]:
        """Pay out everything a position is owed (fees and burned principal), after crediting its latest fees."""
        pos = self.positions[(owner, lower, upper)]
        if pos.liquidity:
            self._settle_fees(pos, lower, upper)
        amount_x, amount_y = pos.owed_x, pos.owed_y
        pos.owed_x = pos.owed_y = 0
        self.balance_x -= amount_x
        self.balance_y -= amount_y
        if pos.liquidity == 0:
            del self.positions[(owner, lower, upper)]
        return amount_x, amount_y

    def remove_liquidity(self, share_bps: int) -> tuple[int, int]:
        """Burn `share_bps` of every position (rounded down) and collect it, as a liquidity provider leaving gradually."""
        if not 0 < share_bps < 10_000:
            raise PoolError("share_bps must be in (0, 10000)")
        total_x = total_y = 0
        for owner, lower, upper in sorted(self.positions):
            liquidity = self.positions[(owner, lower, upper)].liquidity * share_bps // 10_000
            if liquidity:
                self.burn(owner, lower, upper, liquidity)
            got_x, got_y = self.collect(owner, lower, upper)
            total_x += got_x
            total_y += got_y
        return total_x, total_y

    # ---- swaps ----

    def _next_tick(self, x_to_y: bool) -> int | None:
        """The next initialized tick in the direction of travel: at or below the current tick going down, above going up."""
        if x_to_y:
            i = bisect_right(self.initialized, self.tick)
            return self.initialized[i - 1] if i else None
        i = bisect_right(self.initialized, self.tick)
        return self.initialized[i] if i < len(self.initialized) else None

    def _run_swap(self, amount_in: int, x_to_y: bool, commit: bool) -> tuple[int, list[Step]]:
        """Walk the swap step by step. Without `commit` every change is undone, so it doubles as the quote."""
        if amount_in <= 0:
            raise PoolError("amount_in must be positive")
        saved = (self.sqrt_price, self.tick, self.liquidity, self.fee_growth_global_x, self.fee_growth_global_y)
        crossed: list[tuple[int, int, int]] = []  # (tick, its outside growth before the crossing)
        steps: list[Step] = []
        remaining, out = amount_in, 0
        try:
            while remaining > 0:
                nxt = self._next_tick(x_to_y)
                if nxt is not None:
                    target = sqrt_price_at_tick(nxt)
                else:
                    target = MIN_SQRT_PRICE if x_to_y else MAX_SQRT_PRICE
                    if target == self.sqrt_price:
                        raise InsufficientLiquidity("the price reached the end of the tick range")
                start = self.sqrt_price
                s_next, used, got, fee = swap_step(start, target, self.liquidity, remaining, self.fee_bps)
                remaining -= used + fee
                out += got
                if fee:  # a step with a fee always has liquidity: with none, it costs nothing to reach the target
                    if x_to_y:
                        self.fee_growth_global_x += fee * Q128 // self.liquidity
                    else:
                        self.fee_growth_global_y += fee * Q128 // self.liquidity
                steps.append(Step(start, s_next, self.liquidity, used, got, fee))
                self.sqrt_price = s_next
                if s_next == target and nxt is not None:
                    info = self.ticks[nxt]
                    crossed.append((nxt, info.fee_growth_outside_x, info.fee_growth_outside_y))
                    self._cross(nxt, x_to_y)
                else:
                    self.tick = tick_at_sqrt_price(s_next)
        except PoolError:
            self._undo(saved, crossed)
            raise
        if not commit:
            self._undo(saved, crossed)
        return out, steps

    def _cross(self, tick: int, x_to_y: bool) -> None:
        """Move across an initialized tick: flip its outside growth and add or remove its net liquidity."""
        info = self.ticks[tick]
        info.fee_growth_outside_x = self.fee_growth_global_x - info.fee_growth_outside_x
        info.fee_growth_outside_y = self.fee_growth_global_y - info.fee_growth_outside_y
        if x_to_y:
            self.liquidity -= info.liquidity_net
            self.tick = tick - 1
        else:
            self.liquidity += info.liquidity_net
            self.tick = tick

    def _undo(self, saved: tuple[int, int, int, int, int], crossed: list[tuple[int, int, int]]) -> None:
        self.sqrt_price, self.tick, self.liquidity, self.fee_growth_global_x, self.fee_growth_global_y = saved
        for tick, outside_x, outside_y in crossed:
            self.ticks[tick].fee_growth_outside_x = outside_x
            self.ticks[tick].fee_growth_outside_y = outside_y

    def quote_exact_in(self, amount_in: int, *, x_to_y: bool) -> int:
        """Return the output for paying `amount_in`, without changing the pool."""
        return self._run_swap(amount_in, x_to_y, commit=False)[0]

    def swap_exact_in(self, amount_in: int, *, x_to_y: bool, min_out: int = 0) -> int:
        """Pay `amount_in`, cross ticks as needed and return the output; refuse if it falls below `min_out`."""
        out, steps = self._run_swap(amount_in, x_to_y, commit=False)
        if out < min_out:
            raise PoolError(f"output {out} is below the minimum {min_out}")
        out, steps = self._run_swap(amount_in, x_to_y, commit=True)
        self.last_steps = steps
        if x_to_y:
            self.balance_x += amount_in
            self.balance_y -= out
        else:
            self.balance_y += amount_in
            self.balance_x -= out
        return out
